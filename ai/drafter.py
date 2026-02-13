# ai/drafter.py
"""
AI Proposal Drafter – Architecture Document Section 4.2.

Supports two modes (same as evaluator):
  - **Batch mode** (gemini_use_batch=True): Single Batch API call, 50% cost.
  - **Real-time mode** (default): Sequential requests, free-tier friendly.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from google import genai
from pydantic import ValidationError

from ai.rate_limiter import BatchRateLimiter
from ai.schemas import JobEvaluation, ProposalDraft
from config import Settings
from log import get_logger

log = get_logger(__name__)


def _parse_retry_delay(error_str: str, default: float = 60.0) -> float:
    """Extract retryDelay seconds from a Gemini 429 error message."""
    m = re.search(r"(?:retry\s+in\s+|retryDelay['\"]?\s*:\s*['\"]?)(\d+(?:\.\d+)?)\s*s", error_str)
    if m:
        return float(m.group(1)) + 1.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*ms", error_str)
    if m:
        return float(m.group(1)) / 1000.0 + 1.0
    return default

def _extract_json(text: str) -> str:
    """Extract JSON from text that may be wrapped in markdown code fences."""
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        return m.group(0).strip()
    return text.strip()


_DRAFT_SYSTEM_PROMPT = """\
<role>
You are a high-converting Upwork proposal writer. You write short, direct,
outcome-focused proposals that get replies.
</role>

<rules>
1. TOTAL LENGTH: 90–140 words. Never exceed 140 words. This is critical.
2. Write in first person as the freelancer.
3. Do NOT start with "Dear Client", "Hi there", "I hope this finds you well", or any greeting.
4. Do NOT use filler phrases like "I was excited to see", "immediately caught my eye",
   "I'm confident I can deliver", "I was particularly interested".
5. Do NOT list your entire background or philosophy. No self-focused paragraphs.
6. Do NOT fabricate experience, projects, or credentials not in the profile.
7. Do NOT reference the client's location, country, spend, reviews, or hire history.
8. Do NOT admit missing skills openly. Reframe gaps as adaptability:
   BAD: "While I haven't used GoHighLevel..."
   GOOD: "I've built similar CRM integrations and can adapt quickly."
9. ALWAYS include a delivery timeline (e.g. "I can deliver a working version in 3–5 days").
10. ALWAYS end with a simple call-to-action question (e.g. "Want to review your schema together?").
</rules>

<formula>
Follow this exact structure:
1) HOOK (1–2 lines): Show you understand their specific problem. Use their words.
2) SOLUTION (2–3 lines): Explain how you'll solve it. Be concrete and technical.
3) PROOF (1–2 lines): One concrete past result with numbers if possible.
4) TIMELINE + CTA (1–2 lines): Delivery estimate + a question to start conversation.
</formula>

<tone>
- Direct, not formal. You're a freelancer, not a consulting firm.
- Focus 40% on their problem, 40% on your solution, 20% on proof.
- Replace feelings with outcomes. Say what you'll build, not how you feel.
</tone>

<output_format>
Respond ONLY with valid JSON matching the provided schema. No preamble, no markdown fences.
The JSON object must have these exact fields:
{{
  "cover_letter": "string, 90-140 words, following the formula above",
  "proposed_rate": 50.0,
  "key_selling_points": ["point1", "point2", "point3"],
  "estimated_duration": "e.g. 3-5 days"
}}
</output_format>
"""


def _build_draft_prompt(
    job: dict[str, Any],
    profile: dict[str, Any],
    evaluation: JobEvaluation,
) -> str:
    """Build the user-turn drafting prompt with full context."""
    return f"""\
<context>
<freelancer_profile>
Skills: {json.dumps(profile.get("skills", []))}
Categories: {json.dumps(profile.get("categories", []))}
Desired hourly rate: ${profile.get("hourly_rate", "N/A")}/hr
Bio: {profile.get("bio", "N/A")}
</freelancer_profile>

<job_posting>
Title: {job.get("title", "N/A")}
Description: {job.get("description", "N/A")}
Required skills: {json.dumps(job.get("skills", []))}
Category: {job.get("category", "N/A")}
Budget: {json.dumps(job.get("budget", {}))}
</job_posting>

<alignment_evaluation>
Matched skills: {json.dumps(evaluation.matched_skills)}
Missing skills: {json.dumps(evaluation.missing_skills)}
Suggested rate: ${evaluation.suggested_rate}/hr
Reasoning: {evaluation.reasoning}
</alignment_evaluation>
</context>

<task>
Draft a short, high-converting proposal (90-140 words) for this job.
Follow the HOOK → SOLUTION → PROOF → TIMELINE+CTA formula exactly.
Focus on the client's problem and your concrete solution — not your background.
Set proposed_rate close to the suggested_rate from the evaluation.
Include a specific delivery timeline and end with a question.
</task>
"""


# ── Polling constants ────────────────────────────────────────────────────
_POLL_INTERVAL_SECONDS = 10
_MAX_POLL_SECONDS = 600

_COMPLETED_STATES = frozenset({
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
})


class BatchDraftError(Exception):
    """Raised when the Gemini batch drafting job fails."""


class ProposalDrafter:
    """
    Drafts proposals for matched jobs using Gemini.

    Supports batch mode (Tier 1+) and real-time sequential mode (free tier).
    """

    def __init__(self, settings: Settings, rate_limiter: BatchRateLimiter) -> None:
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._model = f"models/{settings.gemini_model}"
        self._temperature = settings.gemini_temperature
        self._limiter = rate_limiter
        self._use_batch = settings.gemini_use_batch
        self._rpm = settings.gemini_rpm
        self._is_gemma = "gemma" in settings.gemini_model.lower()

    async def draft_batch(
        self,
        matched_jobs: list[dict[str, Any]],
        evaluations: dict[str, JobEvaluation],
        profile: dict[str, Any],
    ) -> dict[str, ProposalDraft]:
        """Generate proposal drafts for matched jobs."""
        if not matched_jobs:
            return {}

        if self._use_batch:
            return await self._draft_batch_api(matched_jobs, evaluations, profile)
        else:
            return await self._draft_realtime(matched_jobs, evaluations, profile)

    # ══════════════════════════════════════════════════════════════════════
    # REAL-TIME MODE
    # ══════════════════════════════════════════════════════════════════════

    async def _draft_realtime(
        self,
        matched_jobs: list[dict[str, Any]],
        evaluations: dict[str, JobEvaluation],
        profile: dict[str, Any],
    ) -> dict[str, ProposalDraft]:
        """Send one draft request per job, rate-limited."""
        total = len(matched_jobs)
        log.info("realtime_draft_start", job_count=total, rpm=self._rpm)

        schema = ProposalDraft.model_json_schema()
        results: dict[str, ProposalDraft] = {}
        delay = 60.0 / self._rpm

        for i, job in enumerate(matched_jobs):
            upwork_id = job["upwork_id"]
            evaluation = evaluations[upwork_id]
            prompt = _build_draft_prompt(job, profile, evaluation)

            for attempt in range(3):
                try:
                    config: dict[str, Any] = {
                        "temperature": self._temperature,
                    }
                    prompt_text = prompt
                    if not self._is_gemma:
                        config["system_instruction"] = {"parts": [{"text": _DRAFT_SYSTEM_PROMPT}]}
                        config["response_mime_type"] = "application/json"
                        config["response_schema"] = schema
                    else:
                        prompt_text = _DRAFT_SYSTEM_PROMPT + "\n\n" + prompt_text

                    response = await asyncio.to_thread(
                        self._client.models.generate_content,
                        model=self._model,
                        contents=[{"parts": [{"text": prompt_text}], "role": "user"}],
                        config=config,
                    )

                    raw_text = response.text
                    if self._is_gemma:
                        raw_text = _extract_json(raw_text)
                    draft = ProposalDraft.model_validate_json(raw_text)
                    results[upwork_id] = draft

                    log.info(
                        "realtime_draft_result",
                        progress=f"{i+1}/{total}",
                        upwork_id=upwork_id,
                        rate=draft.proposed_rate,
                        title=job.get("title", "")[:60],
                    )
                    break  # success

                except (ValidationError, json.JSONDecodeError) as exc:
                    log.error("realtime_draft_parse_failed", upwork_id=upwork_id, error=str(exc))
                    break  # don't retry parse errors

                except Exception as exc:
                    err_str = str(exc)
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        wait = _parse_retry_delay(err_str)
                        log.warning(
                            "realtime_draft_rate_limited",
                            upwork_id=upwork_id,
                            attempt=attempt + 1,
                            wait_seconds=wait,
                        )
                        await asyncio.sleep(wait)
                        continue  # retry
                    elif "503" in err_str or "UNAVAILABLE" in err_str:
                        wait = 5.0 * (attempt + 1)
                        log.warning(
                            "realtime_draft_unavailable",
                            upwork_id=upwork_id,
                            attempt=attempt + 1,
                            wait_seconds=wait,
                        )
                        await asyncio.sleep(wait)
                        continue  # retry
                    else:
                        log.error("realtime_draft_request_failed", upwork_id=upwork_id, error=err_str)
                        break

            if i < total - 1:
                await asyncio.sleep(delay)

        log.info("realtime_draft_complete", total=total, parsed=len(results))
        return results

    # ══════════════════════════════════════════════════════════════════════
    # BATCH MODE
    # ══════════════════════════════════════════════════════════════════════

    async def _draft_batch_api(
        self,
        matched_jobs: list[dict[str, Any]],
        evaluations: dict[str, JobEvaluation],
        profile: dict[str, Any],
    ) -> dict[str, ProposalDraft]:
        """Submit all drafts as a single Gemini Batch API call."""
        log.info("batch_draft_start", job_count=len(matched_jobs))

        schema = ProposalDraft.model_json_schema()
        inline_requests: list[dict[str, Any]] = []

        for job in matched_jobs:
            upwork_id = job["upwork_id"]
            evaluation = evaluations[upwork_id]
            prompt = _build_draft_prompt(job, profile, evaluation)

            inline_requests.append({
                "contents": [
                    {"parts": [{"text": prompt}], "role": "user"},
                ],
                "config": {
                    "system_instruction": {
                        "parts": [{"text": _DRAFT_SYSTEM_PROMPT}],
                    },
                    "response_mime_type": "application/json",
                    "response_schema": schema,
                    "temperature": self._temperature,
                },
            })

        estimated_tokens = len(inline_requests) * 700

        async with self._limiter.acquire_batch(estimated_tokens=estimated_tokens):
            batch_job = await asyncio.to_thread(
                self._client.batches.create,
                model=self._model,
                src=inline_requests,
                config={"display_name": f"batch-draft-{int(time.time())}"},
            )
            job_name = batch_job.name
            log.info("batch_draft_submitted", batch_name=job_name, requests=len(inline_requests))
            batch_job = await self._poll_until_done(job_name)

        return self._parse_draft_responses(batch_job, matched_jobs)

    # ── Shared helpers ───────────────────────────────────────────────────

    async def _poll_until_done(self, job_name: str) -> Any:
        """Poll the batch job until terminal state."""
        elapsed = 0.0
        while elapsed < _MAX_POLL_SECONDS:
            batch_job = await asyncio.to_thread(
                self._client.batches.get, name=job_name
            )
            state = batch_job.state
            state_name = state.name if hasattr(state, "name") else str(state)

            if state_name in _COMPLETED_STATES:
                log.info("batch_draft_done", batch_name=job_name, state=state_name)
                if state_name != "JOB_STATE_SUCCEEDED":
                    raise BatchDraftError(
                        f"Batch {job_name} ended with state {state_name}"
                    )
                return batch_job

            log.debug(
                "batch_draft_polling",
                batch_name=job_name,
                state=state_name,
                elapsed=elapsed,
            )
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
            elapsed += _POLL_INTERVAL_SECONDS

        raise BatchDraftError(
            f"Batch {job_name} did not complete within {_MAX_POLL_SECONDS}s"
        )

    def _parse_draft_responses(
        self,
        batch_job: Any,
        matched_jobs: list[dict[str, Any]],
    ) -> dict[str, ProposalDraft]:
        """Parse inline batch responses into validated ProposalDraft objects."""
        results: dict[str, ProposalDraft] = {}

        inlined = (
            batch_job.dest.inlined_responses
            if batch_job.dest and batch_job.dest.inlined_responses
            else []
        )

        if len(inlined) != len(matched_jobs):
            log.warning(
                "batch_draft_response_count_mismatch",
                expected=len(matched_jobs),
                received=len(inlined),
            )

        for idx, (job, inline_resp) in enumerate(zip(matched_jobs, inlined)):
            upwork_id = job.get("upwork_id", f"unknown-{idx}")

            if not inline_resp.response:
                error_info = getattr(inline_resp, "error", "unknown error")
                log.error("batch_draft_item_error", upwork_id=upwork_id, error=str(error_info))
                continue

            try:
                raw_text = inline_resp.response.text
            except (AttributeError, IndexError):
                log.error("batch_draft_item_no_text", upwork_id=upwork_id)
                continue

            log.debug("batch_draft_raw_response", upwork_id=upwork_id, raw=raw_text)

            try:
                draft = ProposalDraft.model_validate_json(raw_text)
            except (ValidationError, json.JSONDecodeError) as exc:
                log.error(
                    "batch_draft_parse_failed",
                    upwork_id=upwork_id,
                    raw=raw_text,
                    error=str(exc),
                )
                continue

            log.info("batch_draft_item_parsed", upwork_id=upwork_id, rate=draft.proposed_rate)
            results[upwork_id] = draft

        log.info("batch_draft_complete", total=len(matched_jobs), parsed=len(results))
        return results
