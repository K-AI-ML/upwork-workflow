# pipelines/contract_sync.py
"""
Contract Sync Pipeline – Architecture Document Section 7.

Syncs contract status and work diary data from Upwork,
persists changes, and notifies via Slack on status changes.
"""

from __future__ import annotations

from datetime import datetime, timezone

from config import Settings
from db.client import Database
from db.repository import Repository
from log import get_logger
from slack.notifier import SlackNotifier
from upwork.client import UpworkClient
from upwork.contracts import fetch_contract_details, fetch_offers
from upwork.workdiary import fetch_time_report

log = get_logger(__name__)


async def run_contract_sync(
    settings: Settings,
    upwork: UpworkClient,
    db: Database,
    notifier: SlackNotifier,
) -> dict[str, int]:
    """
    Sync active contracts from Upwork and detect status changes.
    """
    log.info("pipeline_contract_sync_start")
    stats = {"contracts_synced": 0, "status_changes": 0, "errors": 0}

    async with db.session() as session:
        repo = Repository(session)
        active_contracts = await repo.get_active_contracts()

        for contract in active_contracts:
            try:
                details = await fetch_contract_details(
                    upwork, contract.upwork_contract_id
                )

                old_status = contract.status
                new_status = details.get("status", old_status)

                # Calculate total earned from time reports
                time_reports = await fetch_time_report(
                    upwork, contract.upwork_contract_id
                )
                total_earned = sum(r.get("charges", 0) or 0 for r in time_reports)

                updated = await repo.upsert_contract({
                    "upwork_contract_id": contract.upwork_contract_id,
                    "job_id": contract.job_id,
                    "client_name": details.get("client_name") or contract.client_name,
                    "status": new_status,
                    "hourly_rate": details.get("hourly_rate") or contract.hourly_rate,
                    "total_earned": total_earned or contract.total_earned,
                    "last_synced_at": datetime.now(timezone.utc),
                })

                stats["contracts_synced"] += 1

                # Notify on status change
                if old_status != new_status:
                    stats["status_changes"] += 1
                    try:
                        await notifier.notify_contract_update(
                            contract_id=contract.upwork_contract_id,
                            client_name=updated.client_name or "Unknown",
                            status=new_status,
                            total_earned=float(updated.total_earned) if updated.total_earned else None,
                        )
                    except Exception:
                        log.exception(
                            "pipeline_contract_notify_failed",
                            contract_id=contract.upwork_contract_id,
                        )
                        stats["errors"] += 1

            except Exception:
                log.exception(
                    "pipeline_contract_sync_failed",
                    contract_id=contract.upwork_contract_id,
                )
                stats["errors"] += 1

        await session.commit()

    log.info("pipeline_contract_sync_complete", **stats)
    return stats


async def run_offer_check(
    settings: Settings,
    upwork: UpworkClient,
    notifier: SlackNotifier,
) -> dict[str, int]:
    """Check for new offers and notify via Slack."""
    log.info("pipeline_offer_check_start")
    stats = {"offers_found": 0, "notifications_sent": 0, "errors": 0}

    # Only notify for actionable offers
    ACTIONABLE_STATES = {"SUBMITTED", "PENDING_VENDOR_ACCEPTANCE", "PENDING_VENDOR_ACCEPTANCE_AFTER_REMINDER"}

    try:
        offers = await fetch_offers(upwork, freelancer_id=settings.upwork_freelancer_id)
        stats["offers_found"] = len(offers)

        for offer in offers:
            state = offer.get("state")
            if state not in ACTIONABLE_STATES:
                continue
            try:
                rate = offer.get("hourly_rate") or offer.get("fixed_budget")
                await notifier.notify_offer_received(
                    client_name=offer.get("client_name", "Unknown"),
                    job_title=offer.get("title", "Untitled"),
                    rate=rate,
                    offer_url=offer.get("job_url", ""),
                    engagement_type=offer.get("type"),
                    created_at=offer.get("start_date"),
                )
                stats["notifications_sent"] += 1
            except Exception:
                log.exception("pipeline_offer_notify_failed", offer_id=offer.get("id"))
                stats["errors"] += 1

    except Exception:
        log.exception("pipeline_offer_check_failed")
        stats["errors"] += 1

    log.info("pipeline_offer_check_complete", **stats)
    return stats
