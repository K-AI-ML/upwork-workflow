# main.py
"""
Entry Point.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys

from aiohttp import web
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ai.drafter import ProposalDrafter
from ai.evaluator import JobEvaluator
from ai.rate_limiter import BatchRateLimiter
from config import Settings, get_settings
from db.client import Database
from log import get_logger, setup_logging
from pipelines.contract_sync import run_contract_sync, run_offer_check
from pipelines.job_discovery import run_job_discovery
from pipelines.message_sync import run_message_sync
from slack.notifier import SlackNotifier
from upwork.client import UpworkClient

log = get_logger(__name__)


class Application:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings)
        self.upwork = UpworkClient(settings)
        self.gemini_limiter = BatchRateLimiter(settings)
        self.evaluator = JobEvaluator(settings, self.gemini_limiter)
        self.drafter = ProposalDrafter(settings, self.gemini_limiter)
        self.notifier = SlackNotifier(settings)
        self.scheduler = AsyncIOScheduler()
        self._runner: web.AppRunner | None = None

    async def startup(self) -> None:
        log.info("app_startup")
        await self.db.create_tables()

        # Start health check server for Cloud Run
        health_app = web.Application()
        health_app.router.add_get("/", self._health_check)
        self._runner = web.AppRunner(health_app)
        await self._runner.setup()
        port = int(os.environ.get("PORT", 8080))
        site = web.TCPSite(self._runner, "0.0.0.0", port)
        await site.start()
        log.info("health_server_started", port=port)

    async def _health_check(self, request: web.Request) -> web.Response:
        return web.Response(text="ok")

    async def shutdown(self) -> None:
        log.info("app_shutdown")
        self.scheduler.shutdown(wait=False)
        if self._runner:
            await self._runner.cleanup()
        await self.upwork.close()
        await self.notifier.close()
        await self.db.close()

    # ── Scheduled job wrappers ───────────────────────────────────────────

    async def _run_job_discovery(self) -> None:
        try:
            stats = await run_job_discovery(
                settings=self.settings,
                upwork=self.upwork,
                db=self.db,
                evaluator=self.evaluator,
                drafter=self.drafter,
                notifier=self.notifier,
            )
            log.info("scheduled_job_discovery_done", **stats)
        except Exception:
            log.exception("scheduled_job_discovery_error")

    async def _run_contract_sync(self) -> None:
        try:
            stats = await run_contract_sync(
                settings=self.settings,
                upwork=self.upwork,
                db=self.db,
                notifier=self.notifier,
            )
            log.info("scheduled_contract_sync_done", **stats)
        except Exception:
            log.exception("scheduled_contract_sync_error")

    async def _run_offer_check(self) -> None:
        try:
            stats = await run_offer_check(
                settings=self.settings,
                upwork=self.upwork,
                notifier=self.notifier,
            )
            log.info("scheduled_offer_check_done", **stats)
        except Exception:
            log.exception("scheduled_offer_check_error")

    async def _run_message_sync(self) -> None:
        try:
            stats = await run_message_sync(
                settings=self.settings,
                upwork=self.upwork,
                db=self.db,
                notifier=self.notifier,
            )
            log.info("scheduled_message_sync_done", **stats)
        except Exception:
            log.exception("scheduled_message_sync_error")

    def register_schedules(self) -> None:
        hour = self.settings.schedule_hour

        self.scheduler.add_job(
            self._run_job_discovery, "cron", hour=hour, minute=0,
            id="job_discovery", replace_existing=True,
        )
        self.scheduler.add_job(
            self._run_contract_sync, "interval", hours=4,
            id="contract_sync", replace_existing=True,
        )
        self.scheduler.add_job(
            self._run_offer_check, "interval", hours=2,
            id="offer_check", replace_existing=True,
        )
        self.scheduler.add_job(
            self._run_message_sync, "interval", minutes=30,
            id="message_sync", replace_existing=True,
        )

        log.info(
            "schedules_registered",
            job_discovery_hour=hour,
            contract_sync="every 4h",
            offer_check="every 2h",
            message_sync="every 30m",
        )


async def run() -> None:
    setup_logging()
    log.info("app_starting")

    try:
        settings = get_settings()
    except Exception:
        log.exception("config_validation_failed")
        sys.exit(1)

    app = Application(settings)

    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()

    def _signal_handler() -> None:
        log.info("shutdown_signal_received")
        shutdown_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _signal_handler)

    try:
        await app.startup()
        app.register_schedules()
        app.scheduler.start()

        log.info("app_running", msg="Waiting for scheduled jobs...")

        log.info("running_initial_job_discovery")
        await app._run_job_discovery()

        await shutdown_event.wait()

    except KeyboardInterrupt:
        pass
    finally:
        await app.shutdown()
        log.info("app_stopped")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
