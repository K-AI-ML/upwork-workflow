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
    url = job_url or job.get("job_url") or f"https://www.upwork.com/jobs/~0{upwork_id}"
    is_match = evaluation.get("is_match", False)
    indicator = "✅ MATCH" if is_match else "❌ SKIP"

    # Fallback plain text (shown in notifications / accessibility)
    fallback = f"{indicator} — {title}"

    # Skills
    matched = evaluation.get("matched_skills", [])
    missing = evaluation.get("missing_skills", [])
    matched_str = ", ".join(matched) if matched else "None"
    missing_str = ", ".join(missing) if missing else "None"

    # Client info
    client = job.get("client_info", {})
    client_parts = []
    if client.get("total_feedback"):
        client_parts.append(f"⭐ {client['total_feedback']}")
    if client.get("total_spent"):
        client_parts.append(f"💰 ${client['total_spent']} spent")
    if client.get("total_hires"):
        client_parts.append(f"👥 {client['total_hires']} hires")
    if client.get("country"):
        client_parts.append(f"📍 {client['country']}")
    client_summary = " · ".join(client_parts) if client_parts else "No client info"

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
        _divider(),
    ]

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
) -> dict[str, Any]:
    """Format a new Upwork message notification."""
    sender = sender or "Unknown"
    content = (content or "")[:2000]
    fallback = f"New message from {sender}"

    blocks: list[dict[str, Any]] = [
        _section(f"*💬 New Upwork Message from {sender}*"),
        _section(content),
    ]
    if thread_url:
        blocks.append(_context(f"<{thread_url}|View conversation on Upwork>"))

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
) -> dict[str, Any]:
    """Format an offer received notification."""
    client_name = client_name or "Unknown"
    job_title = job_title or "Untitled"
    rate_str = f"${rate:.2f}/hr" if rate is not None else "N/A"
    fallback = f"New offer from {client_name} — {job_title}"

    blocks: list[dict[str, Any]] = [
        _section(f"*🎉 New Offer Received*"),
        _fields([
            ("Client", client_name),
            ("Job", job_title),
            ("Rate", rate_str),
        ]),
    ]
    if offer_url:
        blocks.append(_context(f"<{offer_url}|View offer on Upwork>"))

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
