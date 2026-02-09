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
from upwork.queries import ONTOLOGY_CATEGORIES, ONTOLOGY_SKILLS, SEARCH_JOBS

log = get_logger(__name__)


def _normalize_job(node: dict[str, Any]) -> dict[str, Any]:
    """
    Transform a GraphQL job node into a flat dict for database storage.

    Maps MarketplaceJobPostingSearchResult fields to jobs table columns
    (Architecture Section 5.1).
    """
    client_raw = node.get("client") or {}
    skills_raw = node.get("skills") or []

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

    return {
        "upwork_id": str(node["id"]),
        "title": node.get("title", ""),
        "description": node.get("description", ""),
        "skills": [
            {"id": s.get("id"), "name": s.get("prettyName") or s.get("name")}
            for s in skills_raw
        ],
        "category": None,  # Category may not be in search results; populated separately
        "budget": budget,
        "client_info": {
            "total_hires": client_raw.get("totalHires"),
            "total_spent": client_raw.get("totalSpent", {}).get("rawValue") if client_raw.get("totalSpent") else None,
            "total_reviews": client_raw.get("totalReviews"),
            "total_feedback": client_raw.get("totalFeedback"),
            "verification_status": client_raw.get("verificationStatus"),
            "country": (client_raw.get("location") or {}).get("country"),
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

    Architecture Section 2.1 data flow:
      Scheduler → Upwork GraphQL API → Fetch Job Postings

    Uses MarketplaceJobPostingsSearchFilter from the Upwork API docs.
    Returns normalized job dicts ready for database upsert.
    """
    all_jobs: list[dict[str, Any]] = []

    for keyword in search_keywords:
        log.info("upwork_job_search", keyword=keyword)

        variables: dict[str, Any] = {
            "filter": {
                "searchExpression_eq": keyword,
            },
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

        log.info("upwork_job_search_results", keyword=keyword, total=total, fetched=len(edges))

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
    return unique_jobs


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
