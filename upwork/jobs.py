# upwork/jobs.py
"""
Job Fetching – Architecture Document Section 3.3 & 2.1.

Fetches job postings from Upwork using the marketplaceJobPostingsSearch query.
Transforms raw GraphQL responses into normalized dicts for database storage.
"""

from __future__ import annotations

from typing import Any

from log import get_logger
from upwork.client import UpworkClient
from upwork.queries import JOB_CONTENTS, JOB_DETAIL, JOB_DETAIL_BASIC, ONTOLOGY_CATEGORIES, ONTOLOGY_SKILLS, SEARCH_JOBS

log = get_logger(__name__)


def _normalize_job(node: dict[str, Any]) -> dict[str, Any]:
    """
    Transform a GraphQL job node into a flat dict for database storage.

    Maps MarketplaceJobPostingSearchResult fields to jobs table columns
    (Architecture Section 5.1).
    """
    client_raw = node.get("client") or {}
    skills_raw = node.get("skills") or []
    relevance_raw = node.get("relevance") or {}

    budget: dict[str, Any] = {}
    if node.get("amount"):
        budget["fixed"] = {
            "amount": node["amount"].get("rawValue"),
            "currency": node["amount"].get("currency"),
        }
    if node.get("hourlyBudgetMin") or node.get("hourlyBudgetMax"):
        budget["hourly"] = {
            "type": node.get("hourlyBudgetType"),
            "min": node.get("hourlyBudgetMin", {}).get("rawValue") if node.get("hourlyBudgetMin") else None,
            "max": node.get("hourlyBudgetMax", {}).get("rawValue") if node.get("hourlyBudgetMax") else None,
        }

    ct = node.get("ciphertext")
    log.debug("job_node_ids", id=node.get("id"), ciphertext=ct)
    return {
        "upwork_id": str(node["id"]),
        "job_url": f"https://www.upwork.com/jobs/{ct}" if ct else None,
        "title": node.get("title", ""),
        "description": node.get("description", ""),
        "published_date_time": node.get("publishedDateTime"),
        "skills": [
            {"id": s.get("id"), "name": s.get("prettyName") or s.get("name")}
            for s in skills_raw
        ],
        "category": None,  # Category may not be in search results; populated separately
        "budget": budget,
        "client_info": {
            "total_hires": client_raw.get("totalHires"),
            "total_posted_jobs": client_raw.get("totalPostedJobs"),
            "total_spent": client_raw.get("totalSpent", {}).get("rawValue") if client_raw.get("totalSpent") else None,
            "total_reviews": client_raw.get("totalReviews"),
            "total_feedback": client_raw.get("totalFeedback"),
            "verification_status": client_raw.get("verificationStatus"),
            "country": (client_raw.get("location") or {}).get("country"),
            "city": (client_raw.get("location") or {}).get("city"),
            "timezone": (client_raw.get("location") or {}).get("timezone"),
        },
        "total_applicants": node.get("totalApplicants"),
        "relevance": {
            "effective_candidates": relevance_raw.get("effectiveCandidates"),
            "recommended_effective_candidates": relevance_raw.get("recommendedEffectiveCandidates"),
            "unique_impressions": relevance_raw.get("uniqueImpressions"),
            "hours_inactive": relevance_raw.get("hoursInactive"),
        },
        "status": "new",
    }


async def fetch_jobs(
    client: UpworkClient,
    search_keywords: list[str],
    skill_ids: list[str] | None = None,
    category_ids: list[str] | None = None,
    budget_min: int | None = None,
    budget_max: int | None = None,
) -> list[dict[str, Any]]:
    """
    Search Upwork for jobs matching the given filters.

    Performs a dual fetch per keyword — one sorted by RELEVANCE (best fit)
    and one by RECENCY (freshest posts) — then merges and deduplicates.
    This ensures we catch both high-quality matches and brand-new listings
    that haven't been ranked yet.

    Returns normalized job dicts ready for database upsert.
    """
    all_jobs: list[dict[str, Any]] = []

    sort_modes = [
        [{"field": "RELEVANCE"}],
        [{"field": "RECENCY"}],
    ]

    for keyword in search_keywords:
        for sort_attrs in sort_modes:
            sort_name = sort_attrs[0]["field"]
            log.info("upwork_job_search", keyword=keyword, sort=sort_name)

            variables: dict[str, Any] = {
                "filter": {
                    "searchExpression_eq": keyword,
                },
                "sortAttributes": sort_attrs,
            }

            if skill_ids:
                variables["filter"]["skillExpression_eq"] = ",".join(skill_ids)
            if category_ids:
                variables["filter"]["categoryIds_any"] = category_ids
            if budget_min is not None or budget_max is not None:
                budget_range: dict[str, int] = {}
                if budget_min is not None:
                    budget_range["rangeStart"] = budget_min
                if budget_max is not None:
                    budget_range["rangeEnd"] = budget_max
                variables["filter"]["budgetRange_eq"] = budget_range

            data = await client.execute(SEARCH_JOBS, variables)

            search_result = data.get("marketplaceJobPostingsSearch", {})
            edges = search_result.get("edges", [])
            total = search_result.get("totalCount", 0)

            log.info(
                "upwork_job_search_results",
                keyword=keyword,
                sort=sort_name,
                total=total,
                fetched=len(edges),
            )

            for edge in edges:
                node = edge.get("node", {})
                if node.get("id"):
                    all_jobs.append(_normalize_job(node))

    # Deduplicate by upwork_id across keyword searches
    seen: set[str] = set()
    unique_jobs: list[dict[str, Any]] = []
    for job in all_jobs:
        if job["upwork_id"] not in seen:
            seen.add(job["upwork_id"])
            unique_jobs.append(job)

    log.info("upwork_jobs_fetched_total", total=len(unique_jobs))

    # ── Enrich with ciphertext for Upwork job URLs ───────────────────────
    has_url = [job for job in unique_jobs if job.get("job_url")]
    missing_url = [job for job in unique_jobs if not job.get("job_url")]
    log.info("upwork_job_urls", from_search=len(has_url), missing=len(missing_url))
    if missing_url:
        job_ids = [job["upwork_id"] for job in missing_url]
        try:
            contents_data = await client.execute(
                JOB_CONTENTS, {"ids": job_ids}
            )
            contents = contents_data.get("marketplaceJobPostingsContents") or []
            cipher_map = {
                str(c["id"]): c.get("ciphertext")
                for c in contents if c.get("ciphertext")
            }
            for job in missing_url:
                ct = cipher_map.get(job["upwork_id"])
                if ct:
                    job["job_url"] = f"https://www.upwork.com/jobs/{ct}"
            log.info("upwork_ciphertexts_fetched", resolved=len(cipher_map), total=len(job_ids))
        except Exception:
            log.warning("upwork_ciphertexts_fetch_failed", exc_info=True)
            # Non-fatal: URLs will be missing but pipeline continues

    # Filter out jobs from blocked client locations
    blocked_countries = {"Israel"}
    blocked_timezones = {"Asia/Jerusalem"}
    filtered_jobs = [
        job for job in unique_jobs
        if (job.get("client_info", {}).get("country") or "") not in blocked_countries
        and (job.get("client_info", {}).get("timezone") or "") not in blocked_timezones
    ]
    if len(filtered_jobs) < len(unique_jobs):
        log.info(
            "upwork_jobs_filtered_by_location",
            removed=len(unique_jobs) - len(filtered_jobs),
            remaining=len(filtered_jobs),
        )

    return filtered_jobs


async def fetch_categories(client: UpworkClient) -> list[dict[str, Any]]:
    """Fetch Upwork ontology categories (Common Entities)."""
    data = await client.execute(ONTOLOGY_CATEGORIES)
    return data.get("ontologyCategories", [])


async def fetch_skills(
    client: UpworkClient,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Fetch Upwork ontology skills (Common Entities), paginated."""
    data = await client.execute(
        ONTOLOGY_SKILLS,
        variables={"limit": limit, "offset": offset},
    )
    return data.get("ontologySkills", [])


async def fetch_job_detail(
    client: UpworkClient,
    upwork_id: str,
) -> dict[str, Any] | None:
    """
    Fetch detailed job info: activity stats + bid stats + rich client data.

    Tries JOB_DETAIL first (includes bid stats). If permission denied,
    falls back to JOB_DETAIL_BASIC (without bid stats).
    Called only for matched jobs to minimize API calls.
    Returns a dict with 'activity' and 'client_detail' keys, or None on failure.
    """
    from upwork.client import UpworkGraphQLError

    posting = None
    for query in (JOB_DETAIL, JOB_DETAIL_BASIC):
        try:
            data = await client.execute(query, {"id": upwork_id})
            posting = data.get("marketplaceJobPosting")
            break
        except UpworkGraphQLError as exc:
            if query is JOB_DETAIL:
                # First query (with bid stats) failed — fall back to basic
                log.debug("job_detail_falling_back_to_basic", upwork_id=upwork_id, error=str(exc)[:200])
                continue
            # Basic query also failed — give up
            log.warning("job_detail_fetch_failed", upwork_id=upwork_id, error=str(exc)[:200])
            return None
        except Exception:
            log.warning("job_detail_fetch_failed", upwork_id=upwork_id, exc_info=True)
            return None

    if not posting:
        log.warning("job_detail_empty", upwork_id=upwork_id)
        return None

    # Activity stats
    activity_stat = posting.get("activityStat") or {}
    job_activity = activity_stat.get("jobActivity") or {}
    bid_stats = activity_stat.get("applicationsBidStats") or {}

    activity: dict[str, Any] = {
        "total_hired": job_activity.get("totalHired"),
        "interviewing": job_activity.get("totalInvitedToInterview"),
        "invites_sent": job_activity.get("invitesSent"),
        "unanswered_invites": job_activity.get("totalUnansweredInvites"),
        "total_offered": job_activity.get("totalOffered"),
        "last_client_activity": job_activity.get("lastClientActivity"),
    }

    # Bid stats (only present if OAuth scope allows)
    if bid_stats:
        activity["avg_bid"] = (bid_stats.get("avgRateBid") or {}).get("rawValue")
        activity["min_bid"] = (bid_stats.get("minRateBid") or {}).get("rawValue")
        activity["max_bid"] = (bid_stats.get("maxRateBid") or {}).get("rawValue")
        activity["avg_interviewed_bid"] = (bid_stats.get("avgInterviewedRateBid") or {}).get("rawValue")

    # Rich client info from clientCompanyPublic
    company_raw = posting.get("clientCompanyPublic") or {}
    pv_raw = company_raw.get("paymentVerification") or {}
    country_raw = company_raw.get("country") or {}

    client_detail = {
        "payment_verified": pv_raw.get("status"),
        "country": country_raw.get("name"),
        "city": company_raw.get("city"),
        "state": company_raw.get("state"),
        "timezone": company_raw.get("timezone"),
    }

    log.info(
        "job_detail_fetched",
        upwork_id=upwork_id,
        hired=activity.get("total_hired"),
        interviewing=activity.get("interviewing"),
        avg_bid=activity.get("avg_bid"),
    )
    return {"activity": activity, "client_detail": client_detail}
