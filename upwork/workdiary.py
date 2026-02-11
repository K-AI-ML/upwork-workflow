# upwork/workdiary.py
"""
Work Diary Tracking – Architecture Document Section 3.3.

Fetches work diary snapshots and time reports from Upwork.
"""

from __future__ import annotations

from typing import Any

from log import get_logger
from upwork.client import UpworkClient
from upwork.queries import CONTRACT_TIME_REPORT, WORK_DIARY_COMPANY

log = get_logger(__name__)


async def fetch_work_diary(
    client: UpworkClient,
    company_id: str,
    date: str,
) -> list[dict[str, Any]]:
    """
    Fetch work diary snapshots for a company on a given date.

    Args:
        company_id: The Upwork company/organization ID.
        date: Date string (format depends on Upwork API, typically YYYYMMDD).
    """
    data = await client.execute(
        WORK_DIARY_COMPANY,
        {"companyId": company_id, "date": date},
    )
    snapshots = data.get("workDiaryCompany", {}).get("snapshots", [])

    results = []
    for snap in snapshots:
        results.append({
            "duration": snap.get("duration"),
            "duration_seconds": snap.get("durationInt"),
            "task_id": (snap.get("task") or {}).get("id"),
            "task_description": (snap.get("task") or {}).get("description"),
            "screenshot_count": len(snap.get("screenshots") or []),
        })

    log.info("upwork_work_diary_fetched", company_id=company_id, date=date, snapshots=len(results))
    return results


async def fetch_time_report(
    client: UpworkClient,
    contract_id: str,
) -> list[dict[str, Any]]:
    """Fetch time report entries for a contract."""
    data = await client.execute(
        CONTRACT_TIME_REPORT,
        {"filter": {"contractIds": [contract_id]}},
    )
    edges = data.get("contractTimeReport", {}).get("edges", [])

    reports = []
    for edge in edges:
        node = edge.get("node", {})
        reports.append({
            "date": node.get("dateWorkedOn"),
            "hours": node.get("totalHoursWorked"),
            "charges": node.get("totalCharges"),
        })

    log.info("upwork_time_report_fetched", contract_id=contract_id, entries=len(reports))
    return reports
