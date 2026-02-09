# ai/drafter.py
"""
AI Proposal Drafter – Architecture Document Section 4.2.

Uses the **Gemini Batch API** to generate proposal drafts for all matched
jobs in a single batch at 50% cost.

Batch flow:
  1. Build one request per matched job (profile + evaluation context → prompt)
  2. Submit inline batch via ``client.batches.create``
  3. Poll until complete
  4. Parse each response through ProposalDraft schema
  5. Return mapping of upwork_id → ProposalDraft
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from google import genai
from pydantic import ValidationError

from ai.rate_limiter import BatchRateLimiter
from ai.schemas import JobEvaluation, ProposalDraft
from config import Settings
from log import get_logger

log = get_logger(__name__)

_DRAFT_SYSTEM_PROMPT = """\
<role>
You are a Proposal Drafter — a skilled copywriter that creates
compelling, professional Upwork proposals tailored to specific job postings.
</role>

<constraints>
1. Write in first person as the freelancer.
2. Reference specific details from the job posting to show you read it.
3. Keep the cover letter concise: 150-300 words.
4. Do NOT fabricate experience, projects, or credentials not in the profile.
5. proposed_rate must be realistic given the evaluation's suggested_rate.
6. key_selling_points should be 3-5 concrete, relevant strengths.
7. estimated_duration should be a realistic range, not a single number.
</constraints>

<output_format>
Respond ONLY with valid JSON matching the provided schema.  No preamble.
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
Client info: {json.dumps(job.get("client_info", {}))}
</job_posting>

<alignment_evaluation>
Matched skills: {json.dumps(evaluation.matched_skills)}
Missing skills: {json.dumps(evaluation.missing_skills)}
Suggested rate: ${evaluation.suggested_rate}/hr
Reasoning: {evaluation.reasoning}
</alignment_evaluation>
</context>

<task>
Draft a tailored proposal for this job posting.
The cover letter should address the client's specific needs mentioned in the description.
Highlight the matched skills and acknowledge any gaps constructively.
Set proposed_rate close to the suggested_rate from the evaluation.
</task>
"""


# ── Polling constants (same as evaluator) ────────────────────────────────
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
    Drafts proposals for matched jobs using the Gemini Batch API.

    All matched jobs are submitted in a single batch.
    Rate limits enforced via BatchRateLimiter (concurrent jobs, enqueued tokens).
    """

    def __init__(self, settings: Settings, rate_limiter: BatchRateLimiter) -> None:
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._model = f"models/{settings.gemini_model}"
        self._temperature = settings.gemini_temperature
        self._limiter = rate_limiter

    async def draft_batch(
        self,
        matched_jobs: list[dict[str, Any]],
        evaluations: dict[str, JobEvaluation],
        profile: dict[str, Any],
    ) -> dict[str, ProposalDraft]:
        """
        Generate proposal drafts for a batch of matched jobs.

        Args:
            matched_jobs: list of job dicts (only those with is_match=True).
            evaluations: mapping upwork_id → JobEvaluation for each job.
            profile: freelancer profile dict.

        Returns:
            dict mapping upwork_id → validated ProposalDraft.
        """
        if not matched_jobs:
            return {}

        log.info("batch_draft_start", job_count=len(matched_jobs))

        # ── 1. Build inline requests ─────────────────────────────────────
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

        # ── 2. Estimate token usage for batch rate limiting ──────────────
        estimated_tokens = len(inline_requests) * 700  # drafts use more context

        # ── 3. Submit batch within rate limiter context ──────────────────
        async with self._limiter.acquire_batch(estimated_tokens=estimated_tokens):
            batch_job = await asyncio.to_thread(
                self._client.batches.create,
                model=self._model,
                src=inline_requests,
                config={"display_name": f"batch-draft-{int(time.time())}"},
            )
            job_name = batch_job.name
            log.info("batch_draft_submitted", batch_name=job_name, requests=len(inline_requests))

            # ── 4. Poll until complete ───────────────────────────────────
            batch_job = await self._poll_until_done(job_name)

        # ── 5. Parse results (outside the limiter — tokens released) ─────
        return self._parse_draft_responses(batch_job, matched_jobs)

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
