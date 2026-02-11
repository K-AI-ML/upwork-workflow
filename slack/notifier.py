# slack/notifier.py
"""
Slack Notifier – Architecture Document Section 6.1.

Uses the official **slack_sdk AsyncWebhookClient** to post messages
to incoming webhook URLs, following the guidance at:
  - https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks
  - https://docs.slack.dev/tools/python-slack-sdk/webhook/

Each notification type has a dedicated incoming webhook URL (from config).
Messages use ``text`` (fallback) + ``blocks`` (Block Kit) format.

The AsyncWebhookClient:
  - Handles HTTP POST with correct Content-Type
  - Provides built-in retry via RetryHandler (ConnectionError + RateLimit)
  - Returns typed WebhookResponse with status_code and body

Architecture Section 6: "Slack is not just notification — it is the UI"
"""

from __future__ import annotations

import asyncio
from typing import Any

from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler
from slack_sdk.webhook.async_client import AsyncWebhookClient

from config import Settings
from log import get_logger
from slack.formatters import (
    format_contract_update,
    format_job_match,
    format_new_message,
    format_offer_received,
    format_work_diary,
)

log = get_logger(__name__)

# Slack webhook rate limit: 1 request/second per webhook URL.
# We add a small buffer between calls on our side as well.
_MIN_INTERVAL_SECONDS = 1.1

# Known Slack webhook error bodies that indicate permanent failure
# (should not be retried).  Reference:
# https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks#errors
_PERMANENT_ERRORS = frozenset({
    "action_prohibited",
    "channel_is_archived",
    "channel_not_found",
    "invalid_payload",
    "invalid_token",
    "no_active_hooks",
    "no_service",
    "no_service_id",
    "no_team",
    "no_text",
    "posting_to_general_channel_denied",
    "team_disabled",
    "too_many_attachments",
    "user_not_found",
})


class SlackWebhookError(Exception):
    """Raised when a Slack webhook call fails."""

    def __init__(self, status_code: int, body: str, webhook_type: str) -> None:
        self.status_code = status_code
        self.body = body
        self.webhook_type = webhook_type
        super().__init__(
            f"Slack webhook '{webhook_type}' failed: "
            f"HTTP {status_code} — {body[:200]}"
        )


def _build_client(url: str) -> AsyncWebhookClient:
    """
    Create an AsyncWebhookClient with rate-limit retry enabled.

    From the Slack SDK docs:
      The built-in RateLimitErrorRetryHandler retries on HTTP 429.
      The default ConnectionErrorRetryHandler is always active.
    """
    client = AsyncWebhookClient(url=url)
    client.retry_handlers.append(
        RateLimitErrorRetryHandler(max_retry_count=2)
    )
    return client


class SlackNotifier:
    """
    Sends notifications to Slack via incoming webhooks using the
    official slack_sdk AsyncWebhookClient.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        # Pre-build a client per webhook URL so retry handlers are attached once
        self._clients: dict[str, AsyncWebhookClient] = {
            "jobs": _build_client(settings.slack_webhook_jobs),
            "messages": _build_client(settings.slack_webhook_messages),
            "contracts": _build_client(settings.slack_webhook_contracts),
            "offers": _build_client(settings.slack_webhook_offers),
            "activity": _build_client(settings.slack_webhook_activity),
        }
        self._last_send_time: float = 0

    async def close(self) -> None:
        """Clean up — AsyncWebhookClient uses aiohttp sessions internally."""
        # The SDK manages its own session lifecycle; no explicit close needed.
        pass

    # ── Internal send ────────────────────────────────────────────────────

    async def _throttle(self) -> None:
        """Respect Slack's 1 req/sec webhook rate limit."""
        now = asyncio.get_event_loop().time()
        elapsed = now - self._last_send_time
        if elapsed < _MIN_INTERVAL_SECONDS:
            await asyncio.sleep(_MIN_INTERVAL_SECONDS - elapsed)
        self._last_send_time = asyncio.get_event_loop().time()

    async def _send(
        self,
        client_key: str,
        payload: dict[str, Any],
        webhook_type: str,
    ) -> bool:
        """
        Send a formatted payload via the named webhook client.

        Follows the official pattern:
          response = await webhook.send(text=..., blocks=...)
          assert response.status_code == 200
          assert response.body == "ok"

        Raises SlackWebhookError on permanent failure.
        Returns True on success.
        """
        await self._throttle()

        client = self._clients[client_key]
        text = payload.get("text", "Notification")
        blocks = payload.get("blocks")

        log.info("slack_send_start", webhook_type=webhook_type)

        response = await client.send(text=text, blocks=blocks)

        if response.status_code == 200 and response.body == "ok":
            log.info("slack_send_success", webhook_type=webhook_type)
            return True

        # Check for permanent errors
        body = response.body or ""
        if body in _PERMANENT_ERRORS:
            log.error(
                "slack_send_permanent_error",
                webhook_type=webhook_type,
                status=response.status_code,
                error=body,
            )
            raise SlackWebhookError(response.status_code, body, webhook_type)

        # Transient failure — log and raise so caller can decide to retry
        log.warning(
            "slack_send_failed",
            webhook_type=webhook_type,
            status=response.status_code,
            body=body[:500],
        )
        raise SlackWebhookError(response.status_code, body, webhook_type)

    # ── Typed notification methods ───────────────────────────────────────

    async def notify_job_match(
        self,
        job: dict[str, Any],
        evaluation: dict[str, Any],
        cover_letter: str,
        job_url: str | None = None,
    ) -> bool:
        """
        Send a job match notification to #upwork-matches.

        Architecture Section 6.2 — rich Block Kit message with:
        title, match status, skills, client info, budget, draft proposal.
        """
        payload = format_job_match(job, evaluation, cover_letter, job_url)
        return await self._send("jobs", payload, "job_match")

    async def notify_new_message(
        self,
        sender: str,
        content: str,
        thread_url: str = "",
        job_title: str | None = None,
        sent_at: str | None = None,
    ) -> bool:
        """Send a new message notification to #upwork-messages."""
        payload = format_new_message(
            sender, content, thread_url,
            job_title=job_title, sent_at=sent_at,
        )
        return await self._send("messages", payload, "new_message")

    async def notify_contract_update(
        self,
        contract_id: str,
        client_name: str,
        status: str,
        total_earned: float | None = None,
    ) -> bool:
        """Send a contract update notification to #upwork-contracts."""
        payload = format_contract_update(
            contract_id, client_name, status, total_earned
        )
        return await self._send("contracts", payload, "contract_update")

    async def notify_offer_received(
        self,
        client_name: str,
        job_title: str,
        rate: float | None = None,
        offer_url: str = "",
        engagement_type: str | None = None,
        created_at: str | None = None,
    ) -> bool:
        """Send an offer received notification to #upwork-offers."""
        payload = format_offer_received(
            client_name, job_title, rate, offer_url,
            engagement_type=engagement_type,
            created_at=created_at,
        )
        return await self._send("offers", payload, "offer_received")

    async def notify_work_diary(
        self,
        contract_id: str,
        hours_today: float,
        screenshots_count: int,
    ) -> bool:
        """Send a work diary notification to #upwork-activity."""
        payload = format_work_diary(contract_id, hours_today, screenshots_count)
        return await self._send("activity", payload, "work_diary")
