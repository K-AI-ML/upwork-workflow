# upwork/contracts.py
"""
Contract Monitoring – Architecture Document Section 3.3.

Fetches contract details and offers from Upwork.
"""

from __future__ import annotations

from typing import Any

from log import get_logger
from upwork.client import UpworkClient
from upwork.queries import CONTRACT_DETAILS, OFFERS_BY_ATTRIBUTE

log = get_logger(__name__)


async def fetch_contract_details(
    client: UpworkClient,
    contract_id: str,
) -> dict[str, Any]:
    """Fetch details of a specific contract."""
    data = await client.execute(CONTRACT_DETAILS, {"contractId": contract_id})
    details = data.get("contractDetails", {})

    return {
        "upwork_contract_id": details.get("id"),
        "title": details.get("title"),
        "status": details.get("status"),
        "hourly_rate": (
            details.get("terms", {}).get("chargeRate", {}).get("rawValue")
            if details.get("terms")
            else None
        ),
        "client_name": details.get("company", {}).get("name") if details.get("company") else None,
    }


async def fetch_offers(
    client: UpworkClient,
    freelancer_id: str = "",
) -> list[dict[str, Any]]:
    """Fetch offers for the freelancer."""
    data = await client.execute(
        OFFERS_BY_ATTRIBUTE,
        {"filter": {
            "id": freelancer_id,
            "searchAttribute": "VendorUser",
            "states": ["New", "Submitted"],
        }},
    )
    raw_offers = data.get("offersByAttribute", {}).get("offers", [])

    offers = []
    for node in raw_offers:
        job = node.get("job") or {}
        job_id = job.get("id")
        job_url = f"https://www.upwork.com/jobs/{job_id}" if job_id else ""
        terms = node.get("offerTerms") or {}
        hourly = terms.get("hourlyTerms") or {}
        fixed = terms.get("fixedPriceTerm") or {}
        rate = (hourly.get("rate") or {}).get("rawValue")
        budget = (fixed.get("budget") or {}).get("rawValue")
        offers.append({
            "id": node.get("id"),
            "title": node.get("title"),
            "state": node.get("state"),
            "type": node.get("type"),
            "message": node.get("messageToContractor"),
            "job_url": job_url,
            "job_id": job_id,
            "client_name": (node.get("client") or {}).get("name"),
            "hourly_rate": rate,
            "fixed_budget": budget,
            "weekly_hours_limit": hourly.get("weeklyHoursLimit"),
            "start_date": terms.get("expectedStartDate"),
        })

    log.info("upwork_offers_fetched", count=len(offers))
    return offers
