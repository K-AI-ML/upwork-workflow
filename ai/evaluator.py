# ai/evaluator.py
"""
AI Job Alignment Evaluator – Architecture Document Section 4.1.

Uses the **Gemini Batch API** to evaluate all new jobs in a single batch
at 50% cost.  Each request embeds the freelancer profile features into
the prompt so the LLM can make a binary match decision (is_match).

Batch flow:
  1. Build one GenerateContentRequest per job (profile → prompt)
  2. Submit as inline batch  (< 20 MB) via ``client.batches.create``
  3. Poll until JOB_STATE_SUCCEEDED / FAILED
  4. Parse each inlined response through the Pydantic schema
  5. Return a list of (upwork_id, JobEvaluation) pairs

If the batch is small enough (≤ 20 MB) we use inline requests/responses
to avoid the File API round-trip.  For very large fetches the caller can
chunk before calling ``evaluate_batch``.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from google import genai
from google.genai import types
from pydantic import ValidationError

from ai.rate_limiter import BatchRateLimiter
from ai.schemas import JobEvaluation
from config import Settings
from log import get_logger

log = get_logger(__name__)

# ── System prompt ────────────────────────────────────────────────────────
# Follows Gemini 3 best-practices: role → constraints → output format
# placed in system instruction, profile context in user turn.

_EVAL_SYSTEM_PROMPT = """\
<role>
You are a Job Alignment Engine — a precise, analytical evaluator
that decides whether an Upwork job posting is a strong fit for a freelancer.
</role>

<instructions>
1. Read the freelancer profile features carefully.
2. Read the job posting.
3. Decide: is this job a strong fit?  Output is_match = true ONLY when:
   - The freelancer possesses the MAJORITY of required skills.
   - The job category aligns with the freelancer's specialisations.
   - The budget or hourly rate is compatible with the freelancer's desired rate.
   - The scope and complexity are realistic for the freelancer's experience.
   - Client quality signals (rating, hire history, spend) are acceptable.
   If ANY of these criteria fail significantly, set is_match = false.
4. Explain your reasoning referencing specific profile features and job details.
5. List matched and missing skills explicitly.
6. Suggest a realistic bid rate.
</instructions>

<constraints>
- Evaluate ONLY based on the profile and job data provided.
- Do NOT invent skills, experience, or qualifications not in the profile.
- Do NOT inflate results to be encouraging — be honest and precise.
- is_match is a BINARY decision, not a score threshold.
</constraints>

<output_format>
Respond ONLY with valid JSON matching the provided schema.  No preamble.
</output_format>
"""


def _build_eval_prompt(job: dict[str, Any], profile: dict[str, Any]) -> str:
    """
    Build the user-turn evaluation prompt.

    The profile features are the matching criteria — they are fully
    embedded here so the LLM has everything it needs to produce the
    binary is_match flag.
    """
    return f"""\
<context>
<freelancer_profile>
Skills: {json.dumps(profile.get("skills", []))}
Categories: {json.dumps(profile.get("categories", []))}
Desired hourly rate: ${profile.get("hourly_rate", "N/A")}/hr
Bio: {profile.get("bio", "N/A")}
Minimum acceptable alignment: the freelancer should possess the majority of \
required skills, the category should be relevant, and the budget should be \
within range of the desired rate.
</freelancer_profile>

<job_posting>
Title: {job.get("title", "N/A")}
Description: {job.get("description", "N/A")}
Required skills: {json.dumps(job.get("skills", []))}
Category: {job.get("category", "N/A")}
Budget: {json.dumps(job.get("budget", {}))}
Client info: {json.dumps(job.get("client_info", {}))}
</job_posting>
</context>

<task>
Decide whether this job is a strong match for the freelancer.
Return a structured JobEvaluation with is_match as a binary true/false.
</task>
"""


# ── Batch polling constants ──────────────────────────────────────────────
_POLL_INTERVAL_SECONDS = 10
_MAX_POLL_SECONDS = 600  # 10 minutes — inline batches are fast

_COMPLETED_STATES = frozenset({
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
})


class BatchEvaluationError(Exception):
    """Raised when the Gemini batch job fails or expires."""


class JobEvaluator:
    """
    Evaluates job postings against a user profile using the Gemini Batch API.

    All jobs are submitted in a single batch.  Results are returned as a
    mapping from upwork_id → JobEvaluation.

    Rate limits for the free tier (Flash-Lite 2.5) are enforced via
    BatchRateLimiter before each batch submission.
    """

    def __init__(self, settings: Settings, rate_limiter: BatchRateLimiter) -> None:
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._model = f"models/{settings.gemini_model}"
        self._temperature = settings.gemini_temperature
        self._limiter = rate_limiter

    # ── Public API ───────────────────────────────────────────────────────

    async def evaluate_batch(
        self,
        jobs: list[dict[str, Any]],
        profile: dict[str, Any],
    ) -> dict[str, JobEvaluation]:
        """
        Evaluate a batch of jobs against the profile.

        Args:
            jobs: list of normalised job dicts (must contain "upwork_id").
            profile: freelancer profile dict with skills, categories, rate, bio.

        Returns:
            dict mapping upwork_id → validated JobEvaluation.
            Jobs that failed parsing are logged and omitted.
        """
        if not jobs:
            return {}

        log.info("batch_eval_start", job_count=len(jobs))

        # ── 1. Build inline requests ─────────────────────────────────────
        inline_requests = self._build_inline_requests(jobs, profile)

        # ── 2. Estimate token usage for batch rate limiting ──────────────
        # Rough estimate: ~500 tokens per prompt (profile + job description).
        # The Batch API limit is on enqueued tokens across all active jobs.
        estimated_tokens = len(inline_requests) * 500

        # ── 3. Submit batch within rate limiter context ──────────────────
        # The context manager acquires a concurrent job slot and token
        # budget, then releases both when the batch completes.
        async with self._limiter.acquire_batch(estimated_tokens=estimated_tokens):
            batch_job = await asyncio.to_thread(
                self._client.batches.create,
                model=self._model,
                src=inline_requests,
                config={"display_name": f"batch-eval-{int(time.time())}"},
            )
            job_name = batch_job.name
            log.info("batch_eval_submitted", batch_name=job_name, requests=len(inline_requests))

            # ── 4. Poll until complete ───────────────────────────────────
            batch_job = await self._poll_until_done(job_name)

        # ── 5. Parse results (outside the limiter — tokens released) ─────
        return self._parse_eval_responses(batch_job, jobs)

    # ── Internal helpers ─────────────────────────────────────────────────

    def _build_inline_requests(
        self,
        jobs: list[dict[str, Any]],
        profile: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Build one GenerateContentRequest per job for inline batch submission."""
        schema = JobEvaluation.model_json_schema()
        requests: list[dict[str, Any]] = []

        for job in jobs:
            prompt = _build_eval_prompt(job, profile)
            requests.append({
                "contents": [
                    {"parts": [{"text": prompt}], "role": "user"},
                ],
                "config": {
                    "system_instruction": {
                        "parts": [{"text": _EVAL_SYSTEM_PROMPT}],
                    },
                    "response_mime_type": "application/json",
                    "response_schema": schema,
                    "temperature": self._temperature,
                },
            })

        return requests

    async def _poll_until_done(self, job_name: str) -> Any:
        """Poll the batch job until it reaches a terminal state."""
        elapsed = 0.0
        while elapsed < _MAX_POLL_SECONDS:
            batch_job = await asyncio.to_thread(
                self._client.batches.get, name=job_name
            )
            state = batch_job.state
            state_name = state.name if hasattr(state, "name") else str(state)

            if state_name in _COMPLETED_STATES:
                log.info("batch_eval_done", batch_name=job_name, state=state_name)
                if state_name != "JOB_STATE_SUCCEEDED":
                    raise BatchEvaluationError(
                        f"Batch {job_name} ended with state {state_name}"
                    )
                return batch_job

            log.debug(
                "batch_eval_polling",
                batch_name=job_name,
                state=state_name,
                elapsed=elapsed,
            )
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
            elapsed += _POLL_INTERVAL_SECONDS

        raise BatchEvaluationError(
            f"Batch {job_name} did not complete within {_MAX_POLL_SECONDS}s"
        )

    def _parse_eval_responses(
        self,
        batch_job: Any,
        jobs: list[dict[str, Any]],
    ) -> dict[str, JobEvaluation]:
        """
        Parse inline batch responses into validated JobEvaluation objects.

        Responses are returned in the same order as the input requests,
        so we zip them with the original jobs list to map upwork_id → result.
        """
        results: dict[str, JobEvaluation] = {}

        inlined = (
            batch_job.dest.inlined_responses
            if batch_job.dest and batch_job.dest.inlined_responses
            else []
        )

        if len(inlined) != len(jobs):
            log.warning(
                "batch_eval_response_count_mismatch",
                expected=len(jobs),
                received=len(inlined),
            )

        for idx, (job, inline_resp) in enumerate(zip(jobs, inlined)):
            upwork_id = job.get("upwork_id", f"unknown-{idx}")

            if not inline_resp.response:
                error_info = getattr(inline_resp, "error", "unknown error")
                log.error(
                    "batch_eval_item_error",
                    upwork_id=upwork_id,
                    error=str(error_info),
                )
                continue

            try:
                raw_text = inline_resp.response.text
            except (AttributeError, IndexError):
                log.error("batch_eval_item_no_text", upwork_id=upwork_id)
                continue

            log.debug("batch_eval_raw_response", upwork_id=upwork_id, raw=raw_text)

            try:
                evaluation = JobEvaluation.model_validate_json(raw_text)
            except (ValidationError, json.JSONDecodeError) as exc:
                log.error(
                    "batch_eval_parse_failed",
                    upwork_id=upwork_id,
                    raw=raw_text,
                    error=str(exc),
                )
                continue

            log.info(
                "batch_eval_item_parsed",
                upwork_id=upwork_id,
                is_match=evaluation.is_match,
            )
            results[upwork_id] = evaluation

        log.info(
            "batch_eval_complete",
            total=len(jobs),
            parsed=len(results),
            matches=sum(1 for e in results.values() if e.is_match),
        )
        return results
