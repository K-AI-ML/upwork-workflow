# ai/rate_limiter.py
"""
Gemini Batch API Rate Limiter.

The Batch API has its OWN rate limits, separate from the standard API:
  https://ai.google.dev/gemini-api/docs/rate-limits#batch-mode

Batch API limits:
  - Concurrent batch requests: 100
  - Input file size limit: 2 GB
  - File storage limit: 20 GB
  - Enqueued tokens per model: varies by tier

Enqueued tokens (Tier 1, Flash-Lite 2.5): 10,000,000
  This is the max number of tokens that can be enqueued across ALL
  active batch jobs for a given model.

These are NOT the standard RPM/TPM/RPD limits — those apply only to
the non-batch (interactive) API and are irrelevant here.

This module tracks:
  1. Concurrent batch jobs — blocks if 100 are already in-flight
  2. Enqueued tokens — estimates token usage and blocks if the
     enqueued token budget would be exceeded

Usage:
    limiter = BatchRateLimiter(settings)
    async with limiter.acquire_batch(estimated_tokens=50_000):
        batch_job = client.batches.create(...)
        result = await poll(batch_job)
    # On exit, the slot and tokens are released.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from config import Settings
from log import get_logger

log = get_logger(__name__)

# Hard limit from Gemini docs — applies to all tiers
_MAX_CONCURRENT_BATCH_JOBS = 100


class BatchRateLimiter:
    """
    Client-side rate limiter for the Gemini Batch API.

    Tracks two dimensions:
      1. Concurrent batch jobs (max 100)
      2. Enqueued tokens across all active jobs (per model, per tier)

    Both are released when a batch job completes (via the context manager).
    """

    def __init__(self, settings: Settings) -> None:
        self._max_concurrent = _MAX_CONCURRENT_BATCH_JOBS
        self._max_enqueued_tokens = settings.gemini_batch_enqueued_tokens

        # Semaphore for concurrent job slots
        self._job_semaphore = asyncio.Semaphore(self._max_concurrent)

        # Token budget tracking
        self._enqueued_tokens: int = 0
        self._token_lock = asyncio.Lock()

        log.info(
            "batch_rate_limiter_init",
            max_concurrent=self._max_concurrent,
            max_enqueued_tokens=self._max_enqueued_tokens,
        )

    @asynccontextmanager
    async def acquire_batch(
        self, estimated_tokens: int = 0
    ) -> AsyncGenerator[None, None]:
        """
        Acquire a batch job slot and token budget.

        Use as an async context manager — the slot and tokens are
        released when the block exits (i.e. when the batch job finishes).

        Args:
            estimated_tokens: Estimated total input tokens for this batch.
                Sum of all individual request tokens in the batch.

        Raises:
            BatchTokenBudgetExceeded: if the batch would exceed the
                enqueued token limit even when no other jobs are running.
        """
        # Check if a single batch exceeds the absolute limit
        if estimated_tokens > self._max_enqueued_tokens:
            raise BatchTokenBudgetExceeded(
                f"Batch requires {estimated_tokens:,} tokens but the "
                f"enqueued limit is {self._max_enqueued_tokens:,}. "
                f"Split into smaller batches."
            )

        # Wait for a concurrent job slot
        await self._job_semaphore.acquire()

        # Wait for token budget
        try:
            await self._wait_for_token_budget(estimated_tokens)
        except Exception:
            self._job_semaphore.release()
            raise

        log.info(
            "batch_slot_acquired",
            estimated_tokens=estimated_tokens,
            enqueued_tokens=self._enqueued_tokens,
        )

        try:
            yield
        finally:
            # Release tokens and job slot when batch completes
            async with self._token_lock:
                self._enqueued_tokens = max(
                    0, self._enqueued_tokens - estimated_tokens
                )
            self._job_semaphore.release()
            log.info(
                "batch_slot_released",
                released_tokens=estimated_tokens,
                enqueued_tokens=self._enqueued_tokens,
            )

    async def _wait_for_token_budget(self, tokens_needed: int) -> None:
        """
        Wait until there is enough token budget to enqueue this batch.

        Polls every 30 seconds if the budget is currently exhausted.
        In practice, batches complete quickly so this rarely blocks.
        """
        while True:
            async with self._token_lock:
                if (self._enqueued_tokens + tokens_needed) <= self._max_enqueued_tokens:
                    self._enqueued_tokens += tokens_needed
                    return

            available = self._max_enqueued_tokens - self._enqueued_tokens
            log.warning(
                "batch_token_budget_wait",
                tokens_needed=tokens_needed,
                enqueued=self._enqueued_tokens,
                available=available,
                max=self._max_enqueued_tokens,
            )
            await asyncio.sleep(30)

    @property
    def enqueued_tokens(self) -> int:
        """Current enqueued token count across all active batch jobs."""
        return self._enqueued_tokens

    @property
    def available_slots(self) -> int:
        """Number of concurrent batch job slots available."""
        # Semaphore._value is the internal counter
        return self._job_semaphore._value  # type: ignore[attr-defined]


class BatchTokenBudgetExceeded(Exception):
    """Raised when a single batch exceeds the enqueued token limit."""
