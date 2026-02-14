# main.py
"""
Entry Point — Cloud Run Service with HTTP endpoints.

Cloud Scheduler sends POST requests to trigger pipelines.
Container scales to zero between runs.

Endpoints:
  POST /run/jobs      — Job discovery + evaluate + draft + notify
  POST /run/contracts — Contract sync
  POST /run/offers    — Offer check
  POST /run/messages  — Message polling
  GET  /health        — Health check (also mapped to /)
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys

from aiohttp import web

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
        self.upwork = UpworkClient(settings, db=self.db)
        self.gemini_limiter = BatchRateLimiter(settings)
        self.evaluator = JobEvaluator(settings, self.gemini_limiter)
        self.drafter = ProposalDrafter(settings, self.gemini_limiter)
        self.notifier = SlackNotifier(settings)

    async def startup(self) -> None:
        log.info("app_startup")
        await self.db.create_tables()
        await self.upwork.load_tokens_from_db()

    async def shutdown(self) -> None:
        log.info("app_shutdown")
        await self.upwork.close()
        await self.notifier.close()
        await self.db.close()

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


async def run() -> None:
    """Start HTTP server for Cloud Run."""
    setup_logging()

    try:
        settings = get_settings()
    except Exception:
        log.exception("config_validation_failed")
        sys.exit(1)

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
        log.info("pipeline_triggered", pipeline=pipeline)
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
    log.info("server_starting", port=port)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    # Wait for shutdown signal (SIGTERM from Cloud Run)
    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown_event.set)
    await shutdown_event.wait()

    await runner.cleanup()


def main() -> None:
    """Synchronous entry point."""
    asyncio.run(run())


if __name__ == "__main__":
    main()
