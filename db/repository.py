# db/repository.py
"""
Database Repository – Architecture Document Section 5.

CRUD operations for all entities. Key responsibilities:
  - Deduplicate jobs by upwork_id (Section 2.1 data flow)
  - Prevent duplicate proposals per job
  - Atomic status transitions
  - All writes go through this layer (single owner per module)
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Sequence

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Contract, Job, Message, Proposal
from log import get_logger

log = get_logger(__name__)


class Repository:
    """Encapsulates all database operations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── Jobs ─────────────────────────────────────────────────────────────

    async def upsert_jobs(self, jobs_data: list[dict[str, Any]]) -> list[Job]:
        """
        Bulk upsert jobs, deduplicating on upwork_id.

        Architecture Section 2.1: "Deduplicate (skip seen jobs)"
        Uses PostgreSQL ON CONFLICT DO NOTHING to ensure idempotency.
        Returns only the newly inserted jobs.
        """
        if not jobs_data:
            return []

        # Strip transient fields that aren't DB columns
        _db_columns = {c.name for c in Job.__table__.columns}
        db_jobs = [
            {k: v for k, v in job.items() if k in _db_columns}
            for job in jobs_data
        ]

        stmt = pg_insert(Job).values(db_jobs)
        stmt = stmt.on_conflict_do_nothing(index_elements=["upwork_id"])
        stmt = stmt.returning(Job.__table__.c.id, Job.__table__.c.upwork_id)
        result = await self._session.execute(stmt)
        inserted_rows = result.fetchall()
        await self._session.flush()

        inserted_ids = {row.upwork_id for row in inserted_rows}
        log.info(
            "jobs_upserted",
            total=len(jobs_data),
            new=len(inserted_ids),
            duplicates=len(jobs_data) - len(inserted_ids),
        )

        # Fetch full Job objects for newly inserted
        if not inserted_ids:
            return []

        result = await self._session.execute(
            select(Job).where(Job.upwork_id.in_(inserted_ids))
        )
        return list(result.scalars().all())

    async def get_job_by_upwork_id(self, upwork_id: str) -> Job | None:
        """Fetch a single job by its Upwork ID."""
        result = await self._session.execute(
            select(Job).where(Job.upwork_id == upwork_id)
        )
        return result.scalar_one_or_none()

    async def get_jobs_by_status(self, status: str) -> Sequence[Job]:
        """Fetch all jobs with a given status."""
        result = await self._session.execute(
            select(Job).where(Job.status == status)
        )
        return result.scalars().all()

    async def update_job_evaluation(
        self,
        job_id: uuid.UUID,
        is_match: bool,
        evaluation: dict[str, Any],
        status: str,
    ) -> None:
        """
        Persist Gemini evaluation results on a job.

        The primary decision is the binary is_match flag.
        The full evaluation JSON is stored for auditability (Architecture principle 3).
        """
        await self._session.execute(
            update(Job)
            .where(Job.id == job_id)
            .values(
                is_match=is_match,
                evaluation=evaluation,
                status=status,
            )
        )
        await self._session.flush()
        log.info(
            "job_evaluation_stored",
            job_id=str(job_id),
            is_match=is_match,
            status=status,
        )

    # ── Proposals ────────────────────────────────────────────────────────

    async def create_proposal(
        self,
        job_id: uuid.UUID,
        cover_letter: str,
        proposed_rate: float,
    ) -> Proposal:
        """Create a draft proposal for a job. Prevents duplicates per job."""
        # Check for existing proposal
        result = await self._session.execute(
            select(Proposal).where(Proposal.job_id == job_id)
        )
        existing = result.scalar_one_or_none()
        if existing:
            log.info("proposal_already_exists", job_id=str(job_id), proposal_id=str(existing.id))
            return existing

        proposal = Proposal(
            job_id=job_id,
            cover_letter=cover_letter,
            proposed_rate=proposed_rate,
            status="draft",
        )
        self._session.add(proposal)
        await self._session.flush()
        log.info("proposal_created", job_id=str(job_id), proposal_id=str(proposal.id))
        return proposal

    async def update_proposal_status(
        self,
        proposal_id: uuid.UUID,
        status: str,
        submitted_at: datetime | None = None,
    ) -> None:
        """Transition a proposal's status."""
        values: dict[str, Any] = {"status": status}
        if submitted_at:
            values["submitted_at"] = submitted_at
        await self._session.execute(
            update(Proposal).where(Proposal.id == proposal_id).values(**values)
        )
        await self._session.flush()
        log.info("proposal_status_updated", proposal_id=str(proposal_id), status=status)

    async def get_proposal_by_job(self, job_id: uuid.UUID) -> Proposal | None:
        """Get the proposal for a given job, if one exists."""
        result = await self._session.execute(
            select(Proposal).where(Proposal.job_id == job_id)
        )
        return result.scalar_one_or_none()

    # ── Contracts ────────────────────────────────────────────────────────

    async def upsert_contract(self, data: dict[str, Any]) -> Contract:
        """Upsert a contract by upwork_contract_id."""
        stmt = pg_insert(Contract).values(data)
        stmt = stmt.on_conflict_do_update(
            index_elements=["upwork_contract_id"],
            set_={
                "status": stmt.excluded.status,
                "hourly_rate": stmt.excluded.hourly_rate,
                "total_earned": stmt.excluded.total_earned,
                "last_synced_at": stmt.excluded.last_synced_at,
                "client_name": stmt.excluded.client_name,
            },
        )
        await self._session.execute(stmt)
        await self._session.flush()

        result = await self._session.execute(
            select(Contract).where(
                Contract.upwork_contract_id == data["upwork_contract_id"]
            )
        )
        return result.scalar_one()

    async def get_active_contracts(self) -> Sequence[Contract]:
        """Fetch all contracts with status 'active'."""
        result = await self._session.execute(
            select(Contract).where(Contract.status == "active")
        )
        return result.scalars().all()

    # ── Messages ─────────────────────────────────────────────────────────

    async def upsert_message(self, data: dict[str, Any]) -> tuple[Message, bool]:
        """
        Upsert a message. Returns (message, is_new).

        Deduplicates on upwork_thread_id + sent_at combination.
        """
        # Check for existing
        result = await self._session.execute(
            select(Message).where(
                Message.upwork_thread_id == data.get("upwork_thread_id"),
                Message.sent_at == data.get("sent_at"),
                Message.sender == data.get("sender"),
            )
        )
        existing = result.scalar_one_or_none()
        if existing:
            return existing, False

        message = Message(**data)
        self._session.add(message)
        await self._session.flush()
        return message, True

    async def get_unnotified_messages(self) -> Sequence[Message]:
        """Fetch messages that haven't been sent to Slack yet."""
        result = await self._session.execute(
            select(Message).where(Message.notified == False)  # noqa: E712
        )
        return result.scalars().all()

    async def mark_message_notified(self, message_id: uuid.UUID) -> None:
        """Mark a message as notified (sent to Slack)."""
        await self._session.execute(
            update(Message).where(Message.id == message_id).values(notified=True)
        )
        await self._session.flush()
