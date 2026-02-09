# upwork/proposals.py
"""
Proposal Submission – Architecture Document Section 3.3.

Submits proposals to Upwork and retrieves proposal status.
"""

from __future__ import annotations

from typing import Any

from log import get_logger
from upwork.client import UpworkClient
from upwork.queries import SUBMIT_PROPOSAL, VENDOR_PROPOSALS

log = get_logger(__name__)


async def submit_proposal(
    client: UpworkClient,
    job_posting_id: str,
    cover_letter: str,
    charge_rate: float,
    duration: str | None = None,
) -> dict[str, Any]:
    """
    Submit a proposal to an Upwork job posting.

    Note: The exact mutation input schema depends on Upwork's API version.
    This implements the best approximation from the architecture + API docs.
    """
    log.info(
        "upwork_submit_proposal",
        job_posting_id=job_posting_id,
        charge_rate=charge_rate,
    )

    variables = {
        "input": {
            "jobPostingId": job_posting_id,
            "coverLetter": cover_letter,
            "chargeRate": charge_rate,
        },
    }
    if duration:
        variables["input"]["estimatedDuration"] = duration

    data = await client.execute(SUBMIT_PROPOSAL, variables)
    result = data.get("submitProposal", {})

    log.info(
        "upwork_proposal_submitted",
        job_posting_id=job_posting_id,
        proposal_id=result.get("id"),
        status=result.get("status"),
    )
    return result


async def fetch_proposals(
    client: UpworkClient,
    job_posting_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Fetch vendor proposals (freelancer's own proposals).

    From Upwork API docs: "This query is intended for vendors
    (freelancers and agencies) only, not for clients."
    """
    variables: dict[str, Any] = {}
    if job_posting_ids:
        variables["filter"] = {"jobPostingIds": job_posting_ids}

    data = await client.execute(VENDOR_PROPOSALS, variables)
    edges = data.get("vendorProposals", {}).get("edges", [])

    proposals = []
    for edge in edges:
        node = edge.get("node", {})
        proposals.append({
            "id": node.get("id"),
            "job_id": node.get("marketplaceJobPosting", {}).get("id"),
            "job_title": node.get("marketplaceJobPosting", {}).get("title"),
            "cover_letter": node.get("coverLetter"),
            "status": node.get("status", {}).get("name"),
            "charge_rate": node.get("terms", {}).get("chargeRate", {}).get("rawValue"),
        })

    log.info("upwork_proposals_fetched", count=len(proposals))
    return proposals
