# ai/evaluator.py
"""
AI Job Alignment Evaluator – Architecture Document Section 4.1.

Supports two modes:
  - **Batch mode** (gemini_use_batch=True): Submit all jobs in a single Gemini
    Batch API call at 50% cost.  Requires Tier 1+ quota.
  - **Real-time mode** (default): Send one request at a time, rate-limited to
    stay within free-tier RPM limits.  Slower but works on any tier.

Each request embeds the freelancer profile features into the prompt so the LLM
can make a binary match decision (is_match).
"""

from __future__ import annotations

import asyncio
import json
import re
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


def _parse_retry_delay(error_str: str, default: float = 60.0) -> float:
    """Extract retryDelay seconds from a Gemini 429 error message.

    Looks for patterns like:
      - 'retryDelay': '46s'
      - 'retryDelay': '796.621253ms'
      - 'Please retry in 46.902991399s.'
    Returns the delay in seconds, or *default* if not found.
    """
    # Match "retry in Xs" or "retryDelay: 'Xs'"
    m = re.search(r"(?:retry\s+in\s+|retryDelay['\"]?\s*:\s*['\"]?)(\d+(?:\.\d+)?)\s*s", error_str)
    if m:
        return float(m.group(1)) + 1.0  # +1s buffer

    # Match milliseconds
    m = re.search(r"(\d+(?:\.\d+)?)\s*ms", error_str)
    if m:
        return float(m.group(1)) / 1000.0 + 1.0

    return default


def _extract_json(text: str) -> str:
    """Extract JSON from text that may be wrapped in markdown code fences."""
    # Try to find ```json ... ``` block
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    # Try to find raw JSON object
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        return m.group(0).strip()
    return text.strip()


# ── System prompt ────────────────────────────────────────────────────────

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
Respond ONLY with valid JSON matching the provided schema.  No preamble, no markdown fences.
The JSON object must have these exact fields:
{{
  "is_match": true or false,
  "reasoning": "string explaining your decision",
  "matched_skills": ["list", "of", "matched", "skills"],
  "missing_skills": ["list", "of", "missing", "skills"],
  "suggested_rate": 50.0
}}
</output_format>
"""


def _build_eval_prompt(job: dict[str, Any], profile: dict[str, Any]) -> str:
    """Build the user-turn evaluation prompt."""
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
_MAX_POLL_SECONDS = 600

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
    Evaluates job postings against a user profile using Gemini/Gemma.

    Supports batch mode (Tier 1+) and real-time sequential mode (free tier).
    Gemma models don't support response_schema, so we prompt for JSON and parse.
    """

    def __init__(self, settings: Settings, rate_limiter: BatchRateLimiter) -> None:
        self._client = genai.Client(api_key=settings.gemini_api_key)
        self._model = f"models/{settings.gemini_model}"
        self._temperature = settings.gemini_temperature
        self._limiter = rate_limiter
        self._use_batch = settings.gemini_use_batch
        self._rpm = settings.gemini_rpm
        self._is_gemma = "gemma" in settings.gemini_model.lower()

    # ── Public API ───────────────────────────────────────────────────────

    async def evaluate_batch(
        self,
        jobs: list[dict[str, Any]],
        profile: dict[str, Any],
    ) -> dict[str, JobEvaluation]:
        """
        Evaluate a batch of jobs against the profile.

        Routes to batch or real-time mode based on config.
        """
        if not jobs:
            return {}

        if self._use_batch:
            return await self._evaluate_batch_api(jobs, profile)
        else:
            return await self._evaluate_realtime(jobs, profile)

    # ══════════════════════════════════════════════════════════════════════
    # REAL-TIME MODE — sequential requests with RPM throttling
    # ══════════════════════════════════════════════════════════════════════

    async def _evaluate_realtime(
        self,
        jobs: list[dict[str, Any]],
        profile: dict[str, Any],
    ) -> dict[str, JobEvaluation]:
        """Send one request per job, rate-limited to stay within free-tier RPM.

        On 429 (quota exhausted), parses the retryDelay from the response
        and waits before retrying.  Gives up after 3 consecutive 429s on
        the same job.
        """
        total = len(jobs)
        eta_minutes = round(total * 60.0 / self._rpm / 60.0, 1)
        log.info("realtime_eval_start", job_count=total, rpm=self._rpm, eta_minutes=eta_minutes)

        schema = JobEvaluation.model_json_schema()
        results: dict[str, JobEvaluation] = {}
        delay = 60.0 / self._rpm  # seconds between requests

        for i, job in enumerate(jobs):
            upwork_id = job.get("upwork_id", f"unknown-{i}")

            # Retry loop for 429s
            for attempt in range(3):
                try:
                    config: dict[str, Any] = {
                        "temperature": self._temperature,
                    }
                    # Gemini models support native structured output;
                    # Gemma models need prompt-based JSON.
                    if not self._is_gemma:
                        config["system_instruction"] = {"parts": [{"text": _EVAL_SYSTEM_PROMPT}]}
                        config["response_mime_type"] = "application/json"
                        config["response_schema"] = schema

                    prompt_text = _build_eval_prompt(job, profile)
                    if self._is_gemma:
                        # Prepend system prompt into user message for Gemma
                        prompt_text = _EVAL_SYSTEM_PROMPT + "\n\n" + prompt_text

                    response = await asyncio.to_thread(
                        self._client.models.generate_content,
                        model=self._model,
                        contents=[{"parts": [{"text": prompt_text}], "role": "user"}],
                        config=config,
                    )

                    raw_text = response.text
                    if self._is_gemma:
                        raw_text = _extract_json(raw_text)
                    evaluation = JobEvaluation.model_validate_json(raw_text)
                    results[upwork_id] = evaluation

                    log.info(
                        "realtime_eval_result",
                        progress=f"{i+1}/{total}",
                        upwork_id=upwork_id,
                        is_match=evaluation.is_match,
                        title=job.get("title", "")[:60],
                    )
                    break  # success

                except (ValidationError, json.JSONDecodeError) as exc:
                    log.error("realtime_eval_parse_failed", upwork_id=upwork_id, error=str(exc))
                    break  # don't retry parse errors

                except Exception as exc:
                    err_str = str(exc)
                    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                        wait = _parse_retry_delay(err_str)
                        log.warning(
                            "realtime_eval_rate_limited",
                            upwork_id=upwork_id,
                            attempt=attempt + 1,
                            wait_seconds=wait,
                        )
                        await asyncio.sleep(wait)
                        continue  # retry
                    elif "503" in err_str or "UNAVAILABLE" in err_str:
                        wait = 5.0 * (attempt + 1)  # 5s, 10s, 15s backoff
                        log.warning(
                            "realtime_eval_unavailable",
                            upwork_id=upwork_id,
                            attempt=attempt + 1,
                            wait_seconds=wait,
                        )
                        await asyncio.sleep(wait)
                        continue  # retry
                    else:
                        log.error("realtime_eval_request_failed", upwork_id=upwork_id, error=err_str)
                        break  # don't retry other errors

            # Rate limit: wait between requests (skip after last)
            if i < total - 1:
                await asyncio.sleep(delay)

        log.info(
            "realtime_eval_complete",
            total=total,
            parsed=len(results),
            matches=sum(1 for e in results.values() if e.is_match),
        )
        return results

    # ══════════════════════════════════════════════════════════════════════
    # BATCH MODE — single Batch API call (requires Tier 1+)
    # ══════════════════════════════════════════════════════════════════════

    async def _evaluate_batch_api(
        self,
        jobs: list[dict[str, Any]],
        profile: dict[str, Any],
    ) -> dict[str, JobEvaluation]:
        """Submit all jobs as a single Gemini Batch API call."""
        log.info("batch_eval_start", job_count=len(jobs))

        inline_requests = self._build_inline_requests(jobs, profile)
        estimated_tokens = len(inline_requests) * 500

        async with self._limiter.acquire_batch(estimated_tokens=estimated_tokens):
            batch_job = await asyncio.to_thread(
                self._client.batches.create,
                model=self._model,
                src=inline_requests,
                config={"display_name": f"batch-eval-{int(time.time())}"},
            )
            job_name = batch_job.name
            log.info("batch_eval_submitted", batch_name=job_name, requests=len(inline_requests))
            batch_job = await self._poll_until_done(job_name)

        return self._parse_eval_responses(batch_job, jobs)

    # ── Shared helpers ───────────────────────────────────────────────────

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
        """Parse inline batch responses into validated JobEvaluation objects."""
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
