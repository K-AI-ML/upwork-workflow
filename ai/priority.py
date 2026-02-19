# ai/priority.py
"""
Job Priority Scoring — Composite ranking for matched jobs.

Combines four signals into a single priority score (0–100):
  1. Relevance to skills   (40% weight — from Upwork's relevance data)
  2. Recency               (30% weight — hours since published)
  3. Client total spend     (20% weight — budget signal)
  4. Client rating          (10% weight — feedback score)

The score determines Slack notification order and the priority badge
shown in each notification (🔥 HOT / ⭐ HIGH / 📋 NORMAL).

Design decisions:
  - Each signal is normalized to 0.0–1.0 before weighting.
  - Missing data gets a neutral 0.5 (don't penalize, don't reward).
  - Recency uses exponential decay: jobs lose ~50% score after 24h.
  - Client spend uses log scale (a $100K client isn't 100× better than $1K).
  - Relevance uses inverse of hoursInactive + effectiveCandidates ratio.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from log import get_logger

log = get_logger(__name__)

# ── Weights (must sum to 1.0) ─────────────────────────────────────────────
W_RELEVANCE = 0.40
W_RECENCY = 0.30
W_BUDGET = 0.20
W_RATING = 0.10

# ── Thresholds for priority badges ───────────────────────────────────────
THRESHOLD_HOT = 75     # 🔥 HOT — top tier
THRESHOLD_HIGH = 50    # ⭐ HIGH — above average
# Below 50 = 📋 NORMAL


def _safe_float(val: Any, default: float = 0.0) -> float:
    """Safely convert a value to float."""
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _normalize_relevance(job: dict[str, Any]) -> float:
    """
    Score relevance 0.0–1.0 from Upwork's relevance metrics.

    Uses a combination of:
      - hoursInactive: lower is better (job is fresh and active)
      - effectiveCandidates vs recommendedEffectiveCandidates: ratio
      - uniqueImpressions: lower means less competition

    If relevance data is missing (e.g. recovered jobs), return neutral 0.5.
    """
    rel = job.get("relevance") or {}
    hours_inactive = rel.get("hours_inactive")
    effective = rel.get("effective_candidates")
    recommended = rel.get("recommended_effective_candidates")

    if hours_inactive is None and effective is None:
        return 0.5  # No data — neutral

    score = 0.5  # Start neutral

    # hoursInactive: 0h = 1.0, 48h = ~0.3, 168h (1 week) = ~0.1
    if hours_inactive is not None:
        hi = _safe_float(hours_inactive)
        inactive_score = math.exp(-hi / 48.0)  # Half-life of 48 hours
        score = inactive_score

    # If we have candidate data, boost jobs where recommended > effective
    # (Upwork thinks more people should apply — less saturated)
    if effective is not None and recommended is not None:
        eff = max(_safe_float(effective), 1.0)
        rec = max(_safe_float(recommended), 1.0)
        saturation = min(eff / rec, 2.0) / 2.0  # 0.0 = unsaturated, 1.0 = oversaturated
        score = score * (1.0 - 0.3 * saturation)  # Penalize saturated jobs up to 30%

    return max(0.0, min(1.0, score))


def _normalize_recency(job: dict[str, Any]) -> float:
    """
    Score recency 0.0–1.0 from publishedDateTime.

    Exponential decay: half-life of 24 hours.
      - Just posted: ~1.0
      - 24h ago: ~0.5
      - 48h ago: ~0.25
      - 72h ago: ~0.125

    Falls back to relevance.hoursInactive if publishedDateTime is missing.
    """
    pub = job.get("published_date_time")
    if pub:
        try:
            dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
            hours_ago = (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
            return math.exp(-hours_ago / 24.0)
        except (ValueError, TypeError):
            pass

    # Fallback: use hoursInactive from relevance data
    rel = job.get("relevance") or {}
    hi = rel.get("hours_inactive")
    if hi is not None:
        return math.exp(-_safe_float(hi) / 24.0)

    return 0.5  # No data — neutral


def _normalize_budget(job: dict[str, Any]) -> float:
    """
    Score client total spend 0.0–1.0 using log scale.

    Log scale thresholds:
      - $0:       0.0
      - $1K:      ~0.5
      - $10K:     ~0.67
      - $100K:    ~0.83
      - $1M+:     1.0

    Uses client_info.total_spent (available from search results).
    """
    client = job.get("client_info") or {}
    spent = _safe_float(client.get("total_spent"))

    if spent <= 0:
        return 0.0

    # log10 scale: $1K=3, $10K=4, $100K=5, $1M=6
    # Normalize to 0-1 range where $1M+ = 1.0
    log_spent = math.log10(max(spent, 1.0))
    return max(0.0, min(1.0, log_spent / 6.0))


def _normalize_rating(job: dict[str, Any]) -> float:
    """
    Score client rating 0.0–1.0.

    Uses total_feedback (0.0–5.0 scale) weighted by review count.
    A 5.0 with 1 review is worth less than 4.8 with 50 reviews.
    """
    client = job.get("client_info") or {}
    feedback = _safe_float(client.get("total_feedback"))
    reviews = _safe_float(client.get("total_reviews"))

    if feedback <= 0:
        return 0.5  # No data — neutral

    # Base score from feedback (0–5 → 0–1)
    base = feedback / 5.0

    # Confidence multiplier: more reviews = more trustworthy
    # 0 reviews = 0.5x, 10 reviews = 0.9x, 50+ reviews = 1.0x
    confidence = min(1.0, 0.5 + (reviews / 100.0))

    return base * confidence


def compute_priority_score(job: dict[str, Any]) -> float:
    """
    Compute a composite priority score (0–100) for a job.

    Weights: Relevance 40%, Recency 30%, Budget 20%, Rating 10%.
    """
    relevance = _normalize_relevance(job)
    recency = _normalize_recency(job)
    budget = _normalize_budget(job)
    rating = _normalize_rating(job)

    raw = (
        W_RELEVANCE * relevance
        + W_RECENCY * recency
        + W_BUDGET * budget
        + W_RATING * rating
    )

    score = round(raw * 100, 1)

    log.debug(
        "priority_score",
        upwork_id=job.get("upwork_id"),
        relevance=round(relevance, 3),
        recency=round(recency, 3),
        budget=round(budget, 3),
        rating=round(rating, 3),
        score=score,
    )

    return score


def priority_badge(score: float) -> str:
    """Return an emoji badge based on the priority score."""
    if score >= THRESHOLD_HOT:
        return "🔥 HOT"
    elif score >= THRESHOLD_HIGH:
        return "⭐ HIGH"
    else:
        return "📋 NORMAL"


def sort_by_priority(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Sort jobs by priority score (highest first) and attach scores.

    Adds '_priority_score' and '_priority_badge' keys to each job dict.
    """
    for job in jobs:
        score = compute_priority_score(job)
        job["_priority_score"] = score
        job["_priority_badge"] = priority_badge(score)

    jobs.sort(key=lambda j: j["_priority_score"], reverse=True)

    if jobs:
        log.info(
            "priority_ranking_complete",
            total=len(jobs),
            top_score=jobs[0]["_priority_score"],
            bottom_score=jobs[-1]["_priority_score"],
        )

    return jobs
