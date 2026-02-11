# pipelines/message_sync.py
"""
Message Sync Pipeline – Architecture Document Section 7.

Polls Upwork message rooms, persists new messages, and sends
Slack notifications for unnotified messages.

Deduplication: messages are deduplicated by (thread_id, sent_at, sender).
Notification tracking: each message is marked as notified after Slack delivery.
"""

from __future__ import annotations

from config import Settings
from db.client import Database
from db.repository import Repository
from log import get_logger
from slack.notifier import SlackNotifier
from upwork.client import UpworkClient
from upwork.messages import fetch_room_list

log = get_logger(__name__)


async def run_message_sync(
    settings: Settings,
    upwork: UpworkClient,
    db: Database,
    notifier: SlackNotifier,
) -> dict[str, int]:
    """
    Poll Upwork messages, persist new ones, and notify via Slack.
    """
    log.info("pipeline_message_sync_start")
    stats = {"rooms_checked": 0, "new_messages": 0, "notifications_sent": 0, "errors": 0}

    try:
        rooms = await fetch_room_list(upwork)
        stats["rooms_checked"] = len(rooms)
    except Exception:
        log.exception("pipeline_message_fetch_failed")
        stats["errors"] += 1
        return stats

    # Build room metadata lookup for enriching notifications
    room_meta = {}
    for room in rooms:
        rid = room.get("room_id")
        if rid:
            room_meta[rid] = {
                "topic": room.get("topic"),
                "room_name": room.get("room_name"),
                "room_type": room.get("room_type"),
                "contract_id": room.get("contract_id"),
            }

    async with db.session() as session:
        repo = Repository(session)

        for room in rooms:
            if not room.get("last_message"):
                continue

            msg_data = {
                "upwork_thread_id": room.get("room_id"),
                "sender": room.get("last_message_sender"),
                "content": room.get("last_message"),
                "sent_at": room.get("last_message_time"),
                "notified": False,
            }

            try:
                message, is_new = await repo.upsert_message(msg_data)
                if is_new:
                    stats["new_messages"] += 1
            except Exception:
                log.exception(
                    "pipeline_message_upsert_failed",
                    room_id=room.get("room_id"),
                )
                stats["errors"] += 1
                continue

        await session.commit()

        # Notify for all unnotified messages
        unnotified = await repo.get_unnotified_messages()
        for msg in unnotified:
            try:
                meta = room_meta.get(msg.upwork_thread_id, {})
                await notifier.notify_new_message(
                    sender=msg.sender or "Unknown",
                    content=msg.content or "",
                    thread_url=f"https://www.upwork.com/messages/rooms/{msg.upwork_thread_id}" if msg.upwork_thread_id else "",
                    job_title=meta.get("topic") or meta.get("room_name"),
                    sent_at=msg.sent_at,
                )
                await repo.mark_message_notified(msg.id)
                stats["notifications_sent"] += 1
            except Exception:
                log.exception(
                    "pipeline_message_notify_failed",
                    message_id=str(msg.id),
                )
                stats["errors"] += 1

        await session.commit()

    log.info("pipeline_message_sync_complete", **stats)
    return stats
