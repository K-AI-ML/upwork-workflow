# slack/formatters.py
"""
Slack Message Formatters – Architecture Document Section 6.2.

Produces payloads compatible with Slack **incoming webhooks** as per:
  https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks

Each payload follows the official format:
  {
      "text": "Fallback plain-text summary",
      "blocks": [ ... Block Kit blocks ... ]
  }

The ``text`` field is REQUIRED — it serves as the notification preview
and accessibility fallback.  The ``blocks`` array uses Block Kit
(sections, fields, mrkdwn) for rich formatting.

Reference: Architecture Section 6.2 (Slack Message Format).
"""

from __future__ import annotations

from typing import Any


# ── Block Kit helpers ────────────────────────────────────────────────────

def _section(text: str) -> dict[str, Any]:
    """A simple mrkdwn section block."""
    return {
        "type": "section",
        "text": {"type": "mrkdwn", "text": text},
    }


def _fields(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """A section block with side-by-side field pairs."""
    return {
        "type": "section",
        "fields": [
            {"type": "mrkdwn", "text": f"*{label}*\n{value}"}
            for label, value in pairs
        ],
    }


def _divider() -> dict[str, str]:
    return {"type": "divider"}


def _context(text: str) -> dict[str, Any]:
    """A context block for secondary information."""
    return {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": text}],
    }


# ── Job Match (Section 6.2) ─────────────────────────────────────────────

def format_job_match(
    job: dict[str, Any],
    evaluation: dict[str, Any],
    cover_letter: str,
    job_url: str | None = None,
) -> dict[str, Any]:
    """
    Format a job match notification using Block Kit.

    Architecture Section 6.2 – includes:
      - Job title with link to Upwork posting
      - Match indicator (binary is_match)
      - Matched and missing skills summary
      - Client info: rating, total spend, hire rate
      - Budget/rate details
      - Draft proposal (collapsible section)
      - Reasoning from the AI evaluation

    Returns a dict with ``text`` (fallback) and ``blocks`` (Block Kit).
    """
    title = job.get("title", "Untitled")
    upwork_id = job.get("upwork_id", "")
    url = job_url or job.get("job_url") or f"https://www.upwork.com/jobs/~02{upwork_id}"
    is_match = evaluation.get("is_match", False)
    indicator = "✅ MATCH" if is_match else "❌ SKIP"

    # Fallback plain text (shown in notifications / accessibility)
    fallback = f"{indicator} — {title}"

    # Skills
    matched = evaluation.get("matched_skills", [])
    missing = evaluation.get("missing_skills", [])
    matched_str = ", ".join(matched) if matched else "None"
    missing_str = ", ".join(missing) if missing else "None"

    # Client info (basic from search)
    client = job.get("client_info", {})
    # Rich client detail (from job detail enrichment)
    cd = job.get("client_detail", {})
    client_parts = []
    # Payment verification
    pv = cd.get("payment_verified") or client.get("verification_status")
    if pv:
        pv_lower = str(pv).lower()
        is_verified = pv_lower in ("verified", "active")
        display_status = "VERIFIED" if is_verified else pv.upper()
        client_parts.append(f"{'✅' if is_verified else '❌'} Payment {display_status}")
    # Rating
    feedback = client.get("total_feedback")
    if feedback:
        client_parts.append(f"⭐ {feedback}")
    reviews = client.get("total_reviews")
    if reviews:
        client_parts.append(f"({reviews} reviews)")
    # Spend
    spent = client.get("total_spent")
    if spent:
        # Format large numbers nicely
        try:
            spent_val = float(spent)
            if spent_val >= 1_000_000:
                spent_str = f"${spent_val / 1_000_000:.1f}M"
            elif spent_val >= 1_000:
                spent_str = f"${spent_val / 1_000:.0f}K"
            else:
                spent_str = f"${spent_val:,.0f}"
        except (ValueError, TypeError):
            spent_str = f"${spent}"
        client_parts.append(f"💰 {spent_str} spent")
    # Hires + jobs posted + hire rate
    hires = client.get("total_hires")
    posted = client.get("total_posted_jobs")
    if hires is not None:
        client_parts.append(f"👥 {hires} hires")
    if posted:
        client_parts.append(f"📋 {posted} jobs posted")
    if hires is not None and posted:
        try:
            rate = int(hires) / int(posted) * 100
            client_parts.append(f"📈 {rate:.0f}% hire rate")
        except (ValueError, ZeroDivisionError):
            pass
    # Location
    country = cd.get("country") or client.get("country")
    city = cd.get("city") or client.get("city")
    loc = f"{city}, {country}" if city and country else (country or "")
    if loc:
        tz = cd.get("timezone") or client.get("timezone")
        loc_str = f"📍 {loc}"
        if tz:
            loc_str += f" ({tz})"
        client_parts.append(loc_str)
    client_summary = " · ".join(client_parts) if client_parts else "No client info"

    # Activity stats
    activity = job.get("activity", {})
    total_applicants = job.get("total_applicants")
    activity_parts = []
    published_at = job.get("published_at")
    if published_at:
        try:
            from datetime import datetime, timezone
            dt = datetime.fromisoformat(str(published_at).replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            delta = now - dt
            if delta.days > 0:
                time_str = f"{delta.days}d ago"
            elif delta.seconds >= 3600:
                time_str = f"{delta.seconds // 3600}h ago"
            elif delta.seconds >= 60:
                time_str = f"{delta.seconds // 60}m ago"
            else:
                time_str = "just now"
            activity_parts.append(f"📅 Posted: {time_str} ({dt.strftime('%b %d, %Y %H:%M UTC')})")
        except (ValueError, TypeError):
            activity_parts.append(f"📅 Posted: {published_at}")
    if total_applicants is not None:
        activity_parts.append(f"📨 {total_applicants} proposals")
    if activity.get("interviewing") is not None:
        activity_parts.append(f"🎤 {activity['interviewing']} interviewing")
    if activity.get("invites_sent") is not None:
        activity_parts.append(f"✉️ {activity['invites_sent']} invites sent")
    if activity.get("unanswered_invites") is not None:
        activity_parts.append(f"🔇 {activity['unanswered_invites']} unanswered")
    if activity.get("total_hired") is not None:
        activity_parts.append(f"✅ {activity['total_hired']} hired")
    if activity.get("last_client_activity"):
        # Format as relative time
        try:
            from datetime import datetime, timezone
            dt = datetime.fromisoformat(activity["last_client_activity"].replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            delta = now - dt
            if delta.days > 0:
                time_str = f"{delta.days}d ago"
            elif delta.seconds >= 3600:
                time_str = f"{delta.seconds // 3600}h ago"
            elif delta.seconds >= 60:
                time_str = f"{delta.seconds // 60}m ago"
            else:
                time_str = "just now"
            activity_parts.append(f"🕐 Last active: {time_str}")
        except (ValueError, TypeError):
            activity_parts.append(f"🕐 Last active: {activity['last_client_activity']}")
    # Bid stats (available if OAuth scope includes 'Read marketplace Job Postings')
    if activity.get("avg_bid"):
        bid_str = f"💲 Avg bid: ${activity['avg_bid']}"
        if activity.get("min_bid") and activity.get("max_bid"):
            bid_str += f" (${activity['min_bid']}–${activity['max_bid']})"
        activity_parts.append(bid_str)
    activity_summary = " · ".join(activity_parts) if activity_parts else ""

    # Budget
    budget = job.get("budget", {})
    budget_parts = []
    if budget.get("fixed", {}).get("amount"):
        budget_parts.append(f"Fixed: ${budget['fixed']['amount']}")
    hourly = budget.get("hourly", {})
    if hourly.get("min") or hourly.get("max"):
        h_min = f"${hourly['min']}" if hourly.get("min") else "?"
        h_max = f"${hourly['max']}" if hourly.get("max") else "?"
        budget_parts.append(f"Hourly: {h_min}–{h_max}")
    suggested = evaluation.get("suggested_rate")
    if suggested:
        budget_parts.append(f"Suggested bid: ${suggested}/hr")
    budget_text = " · ".join(budget_parts) if budget_parts else "Not specified"

    reasoning = evaluation.get("reasoning", "")

    blocks: list[dict[str, Any]] = [
        # Header with link
        _section(f"{indicator}  <{url}|*{title}*>"),
        _divider(),
        # Skills
        _fields([
            ("Matched Skills", f"✅ {matched_str}"),
            ("Missing Skills", f"❌ {missing_str}"),
        ]),
        # Budget + Client
        _fields([
            ("Budget", budget_text),
            ("Client", client_summary),
        ]),
    ]

    # Activity stats (if enriched)
    if activity_summary:
        blocks.append(_context(f"📊 *Activity:* {activity_summary}"))

    blocks.append(_divider())

    # Reasoning
    if reasoning:
        blocks.append(_context(f"💡 *Reasoning:* {reasoning[:1000]}"))

    # Cover letter (draft proposal)
    if cover_letter:
        # Truncate for Slack block limits (3000 chars per text block)
        truncated = cover_letter[:2900]
        blocks.append(_section(f"*📝 Draft Proposal*\n{truncated}"))

    return {"text": fallback, "blocks": blocks}


# ── New Message (Section 6.1) ───────────────────────────────────────────

def format_new_message(
    sender: str,
    content: str,
    thread_url: str = "",
    job_title: str | None = None,
    sent_at: str | None = None,
) -> dict[str, Any]:
    """Format a new Upwork message notification."""
    sender = sender or "Unknown"
    content = (content or "")[:2000]
    fallback = f"New message from {sender}"

    # Header
    header = f"*💬 New Message from {sender}*"

    blocks: list[dict[str, Any]] = [
        _section(header),
    ]

    # Job/room context
    if job_title:
        blocks.append(_context(f"📋 *Re:* {job_title}"))

    # Message content
    blocks.append(_section(content))

    # Footer with timestamp and link
    footer_parts = []
    if sent_at:
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
            footer_parts.append(f"🕐 {dt.strftime('%b %d, %Y at %I:%M %p UTC')}")
        except (ValueError, TypeError):
            footer_parts.append(f"🕐 {sent_at}")
    if thread_url:
        footer_parts.append(f"<{thread_url}|View conversation on Upwork>")
    if footer_parts:
        blocks.append(_context(" · ".join(footer_parts)))

    return {"text": fallback, "blocks": blocks}


# ── Contract Update (Section 6.1) ───────────────────────────────────────

def format_contract_update(
    contract_id: str,
    client_name: str,
    status: str,
    total_earned: float | None = None,
) -> dict[str, Any]:
    """Format a contract status change notification."""
    client_name = client_name or "Unknown"
    earned_str = f"${total_earned:.2f}" if total_earned is not None else "N/A"
    fallback = f"Contract {contract_id} — {status}"

    blocks: list[dict[str, Any]] = [
        _section(f"*📋 Contract Update*"),
        _fields([
            ("Contract", contract_id),
            ("Client", client_name),
            ("Status", status),
            ("Total Earned", earned_str),
        ]),
    ]
    return {"text": fallback, "blocks": blocks}


# ── Offer Received (Section 6.1) ────────────────────────────────────────

def format_offer_received(
    client_name: str,
    job_title: str,
    rate: float | None = None,
    offer_url: str = "",
    engagement_type: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Format an offer received notification."""
    client_name = client_name or "Unknown"
    job_title = job_title or "Untitled"
    rate_str = f"${rate:.2f}/hr" if rate is not None else "N/A"
    fallback = f"New offer from {client_name} — {job_title}"

    # Title with job link
    title_display = f"<{offer_url}|{job_title}>" if offer_url else job_title

    blocks: list[dict[str, Any]] = [
        _section(f"*🎉 New Offer Received*"),
        _section(f"*{title_display}*"),
        _fields([
            ("Client", client_name),
            ("Rate", rate_str),
        ]),
    ]

    # Engagement type
    if engagement_type:
        engagement_label = engagement_type.replace("_", " ").title()
        blocks.append(_context(f"⏱️ *Type:* {engagement_label}"))

    # Timestamp
    if created_at:
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            blocks.append(_context(f"🕐 Received: {dt.strftime('%b %d, %Y at %I:%M %p UTC')}"))
        except (ValueError, TypeError):
            blocks.append(_context(f"🕐 Received: {created_at}"))

    if offer_url:
        blocks.append(_context(f"<{offer_url}|View job on Upwork>"))

    return {"text": fallback, "blocks": blocks}


# ── Work Diary (Section 6.1) ────────────────────────────────────────────

def format_work_diary(
    contract_id: str,
    hours_today: float,
    screenshots_count: int,
) -> dict[str, Any]:
    """Format a work diary activity notification."""
    fallback = f"Work diary: {hours_today:.1f}h on contract {contract_id}"

    blocks: list[dict[str, Any]] = [
        _section("*⏱️ Work Diary Update*"),
        _fields([
            ("Contract", contract_id),
            ("Hours Today", f"{hours_today:.1f}h"),
            ("Screenshots", str(screenshots_count)),
        ]),
    ]
    return {"text": fallback, "blocks": blocks}
