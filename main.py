# main.py
"""
Entry Point.

Architecture Document Sections 7 & 10:
  - APScheduler triggers the daily pipeline at the configured hour
  - The service runs as a long-lived Python process
  - Additional pipelines (contracts, messages) run on separate schedules

Lifecycle:
  1. Load and validate configuration
  2. Initialize all clients (Upwork, Database, Gemini, Slack)
  3. Ensure database tables exist
  4. Register scheduled jobs
  5. Run the scheduler until interrupted
"""

from __future__ import annotations

import asyncio
import signal
import sys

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
    """
    Top-level application container.

    Owns the lifecycle of all clients and the scheduler.
    Architecture principle: "One clear owner per module."
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings)
        self.upwork = UpworkClient(settings)

        # Shared rate limiter — single instance enforces Gemini Batch API
        # limits (concurrent jobs, enqueued tokens) across evaluator + drafter.
        self.gemini_limiter = BatchRateLimiter(settings)
        self.evaluator = JobEvaluator(settings, self.gemini_limiter)
        self.drafter = ProposalDrafter(settings, self.gemini_limiter)

        self.notifier = SlackNotifier(settings)
        self.scheduler = AsyncIOScheduler()

    async def startup(self) -> None:
        """Initialize resources and create tables if needed."""
        log.info("app_startup")
        await self.db.create_tables()

    async def shutdown(self) -> None:
        """Clean up all resources."""
        log.info("app_shutdown")
        self.scheduler.shutdown(wait=False)
        await self.upwork.close()
        await self.notifier.close()
        await self.db.close()

    # ── Scheduled job wrappers ───────────────────────────────────────────

    async def _run_job_discovery(self) -> None:
        """Wrapper for the job discovery pipeline with error boundary."""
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
        """Wrapper for the contract sync pipeline."""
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
        """Wrapper for the offer check pipeline."""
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
        """Wrapper for the message sync pipeline."""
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
        """
        Register all scheduled pipelines.

        Architecture Section 10:
          - Job discovery: daily at configured hour
          - Contract sync: every 4 hours
          - Offer check: every 2 hours
          - Message sync: every 30 minutes
        """
        hour = self.settings.schedule_hour

        # Daily job discovery at configured hour
        self.scheduler.add_job(
            self._run_job_discovery,
            "cron",
            hour=hour,
            minute=0,
            id="job_discovery",
            replace_existing=True,
        )

        # Contract sync every 4 hours
        self.scheduler.add_job(
            self._run_contract_sync,
            "interval",
            hours=4,
            id="contract_sync",
            replace_existing=True,
        )

        # Offer check every 2 hours
        self.scheduler.add_job(
            self._run_offer_check,
            "interval",
            hours=2,
            id="offer_check",
            replace_existing=True,
        )

        # Message sync every 30 minutes
        self.scheduler.add_job(
            self._run_message_sync,
            "interval",
            minutes=30,
            id="message_sync",
            replace_existing=True,
        )

        log.info(
            "schedules_registered",
            job_discovery_hour=hour,
            contract_sync="every 4h",
            offer_check="every 2h",
            message_sync="every 30m",
        )


async def run() -> None:
    """Main async entry point."""
    setup_logging()
    log.info("app_starting")

    try:
        settings = get_settings()
    except Exception:
        log.exception("config_validation_failed")
        sys.exit(1)

    app = Application(settings)

    # Handle graceful shutdown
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

        # Run an initial discovery on startup (optional but useful)
        log.info("running_initial_job_discovery")
        await app._run_job_discovery()

        # Wait until shutdown signal
        await shutdown_event.wait()

    except KeyboardInterrupt:
        pass
    finally:
        await app.shutdown()
        log.info("app_stopped")


def main() -> None:
    """Synchronous entry point for console_scripts."""
    asyncio.run(run())


if __name__ == "__main__":
    main()
