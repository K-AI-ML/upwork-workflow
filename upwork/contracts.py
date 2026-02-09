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
    search_attribute: str = "FREELANCER",
    freelancer_id: str = "",
) -> list[dict[str, Any]]:
    """Fetch offers for the freelancer."""
    data = await client.execute(
        OFFERS_BY_ATTRIBUTE,
        {"searchAttribute": search_attribute, "id": freelancer_id},
    )
    edges = data.get("offersByAttribute", {}).get("edges", [])

    offers = []
    for edge in edges:
        node = edge.get("node", {})
        offers.append({
            "id": node.get("id"),
            "title": node.get("title"),
            "status": node.get("status"),
            "job_title": node.get("jobPosting", {}).get("title"),
            "client_name": node.get("client", {}).get("name"),
            "rate": node.get("terms", {}).get("chargeRate", {}).get("rawValue"),
        })

    log.info("upwork_offers_fetched", count=len(offers))
    return offers
