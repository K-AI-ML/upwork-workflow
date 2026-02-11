# main.py
"""
Entry Point — supports two execution modes:

1. **Cloud Run** (RUN_MODE=cloudrun, default): HTTP server that runs
   pipelines on demand, triggered by Cloud Scheduler POST requests.
   Container scales to zero between runs.

2. **Local** (RUN_MODE=local): APScheduler-based daemon with cron
   schedules. Runs as a long-lived process.

Cloud Scheduler setup (4 jobs):
  - Job discovery:  POST /run/jobs       — every 2 hours
  - Contract sync:  POST /run/contracts  — every 4 hours
  - Offer check:    POST /run/offers     — every 2 hours
  - Message sync:   POST /run/messages   — every 30 minutes
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys

from ai.drafter import ProposalDrafter
from ai.evaluator import JobEvaluator
from ai.rate_limiter import BatchRateLimiter
from config import get_settings
from db.client import Database
from log import get_logger, setup_logging
from pipelines.contract_sync import run_contract_sync, run_offer_check
from pipelines.job_discovery import run_job_discovery
from pipelines.message_sync import run_message_sync
from slack.notifier import SlackNotifier
from upwork.client import UpworkClient

log = get_logger(__name__)


class Application:
    """Top-level application container. Owns the lifecycle of all clients."""

    def __init__(self, settings) -> None:
        self.settings = settings
        self.db = Database(settings)
        self.upwork = UpworkClient(settings)
        self.gemini_limiter = BatchRateLimiter(settings)
        self.evaluator = JobEvaluator(settings, self.gemini_limiter)
        self.drafter = ProposalDrafter(settings, self.gemini_limiter)
        self.notifier = SlackNotifier(settings)

    async def startup(self) -> None:
        log.info("app_startup")
        await self.db.create_tables()

    async def shutdown(self) -> None:
        log.info("app_shutdown")
        await self.upwork.close()
        await self.notifier.close()
        await self.db.close()

    # ── Pipeline runners ──────────────────────────────────────────────────

    async def run_jobs(self) -> dict:
        try:
            stats = await run_job_discovery(
                settings=self.settings,
                upwork=self.upwork,
                db=self.db,
                evaluator=self.evaluator,
                drafter=self.drafter,
                notifier=self.notifier,
            )
            log.info("pipeline_jobs_done", **stats)
            return stats
        except Exception:
            log.exception("pipeline_jobs_error")
            return {"error": "job_discovery_failed"}

    async def run_contracts(self) -> dict:
        try:
            stats = await run_contract_sync(
                settings=self.settings,
                upwork=self.upwork,
                db=self.db,
                notifier=self.notifier,
            )
            log.info("pipeline_contracts_done", **stats)
            return stats
        except Exception:
            log.exception("pipeline_contracts_error")
            return {"error": "contract_sync_failed"}

    async def run_offers(self) -> dict:
        try:
            stats = await run_offer_check(
                settings=self.settings,
                upwork=self.upwork,
                notifier=self.notifier,
            )
            log.info("pipeline_offers_done", **stats)
            return stats
        except Exception:
            log.exception("pipeline_offers_error")
            return {"error": "offer_check_failed"}

    async def run_messages(self) -> dict:
        try:
            stats = await run_message_sync(
                settings=self.settings,
                upwork=self.upwork,
                db=self.db,
                notifier=self.notifier,
            )
            log.info("pipeline_messages_done", **stats)
            return stats
        except Exception:
            log.exception("pipeline_messages_error")
            return {"error": "message_sync_failed"}


# ══════════════════════════════════════════════════════════════════════════
# CLOUD RUN MODE — HTTP server triggered by Cloud Scheduler
# ══════════════════════════════════════════════════════════════════════════

async def run_cloudrun(settings) -> None:
    """Start an HTTP server for Cloud Run + Cloud Scheduler."""
    from aiohttp import web

    app_instance = Application(settings)
    await app_instance.startup()

    pipelines = {
        "jobs": app_instance.run_jobs,
        "contracts": app_instance.run_contracts,
        "offers": app_instance.run_offers,
        "messages": app_instance.run_messages,
    }

    async def handle_run(request: web.Request) -> web.Response:
        pipeline = request.match_info["pipeline"]
        if pipeline not in pipelines:
            return web.json_response(
                {"error": f"Unknown pipeline: {pipeline}"},
                status=404,
            )
        log.info("cloudrun_pipeline_triggered", pipeline=pipeline)
        stats = await pipelines[pipeline]()
        return web.json_response(stats)

    async def handle_health(request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    web_app = web.Application()
    web_app.router.add_post("/run/{pipeline}", handle_run)
    web_app.router.add_get("/health", handle_health)
    web_app.router.add_get("/", handle_health)

    async def on_shutdown(web_app: web.Application) -> None:
        await app_instance.shutdown()

    web_app.on_shutdown.append(on_shutdown)

    port = int(os.environ.get("PORT", 8080))
    log.info("cloudrun_server_starting", port=port)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    # Wait for shutdown signal
    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown_event.set)
    await shutdown_event.wait()

    await runner.cleanup()


# ══════════════════════════════════════════════════════════════════════════
# LOCAL MODE — APScheduler long-lived process
# ══════════════════════════════════════════════════════════════════════════

async def run_local(settings) -> None:
    """Run as long-lived process with APScheduler."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    app_instance = Application(settings)

    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown_event.set)

    try:
        await app_instance.startup()

        scheduler = AsyncIOScheduler()
        hour = settings.schedule_hour

        scheduler.add_job(
            app_instance.run_jobs, "cron", hour=hour, minute=0,
            id="job_discovery", replace_existing=True,
        )
        scheduler.add_job(
            app_instance.run_contracts, "interval", hours=4,
            id="contract_sync", replace_existing=True,
        )
        scheduler.add_job(
            app_instance.run_offers, "interval", hours=2,
            id="offer_check", replace_existing=True,
        )
        scheduler.add_job(
            app_instance.run_messages, "interval", minutes=30,
            id="message_sync", replace_existing=True,
        )

        log.info(
            "schedules_registered",
            job_discovery_hour=hour,
            contract_sync="every 4h",
            offer_check="every 2h",
            message_sync="every 30m",
        )

        scheduler.start()

        # Run initial discovery on startup
        log.info("running_initial_job_discovery")
        await app_instance.run_jobs()

        await shutdown_event.wait()
        scheduler.shutdown(wait=False)

    except KeyboardInterrupt:
        pass
    finally:
        await app_instance.shutdown()
        log.info("app_stopped")


# ══════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════

async def run() -> None:
    """Main async entry point — selects mode from settings."""
    setup_logging()

    try:
        settings = get_settings()
    except Exception:
        log.exception("config_validation_failed")
        sys.exit(1)

    mode = settings.run_mode
    log.info("app_starting", mode=mode)

    if mode == "local":
        await run_local(settings)
    else:
        await run_cloudrun(settings)


def main() -> None:
    """Synchronous entry point."""
    asyncio.run(run())


if __name__ == "__main__":
    main()
