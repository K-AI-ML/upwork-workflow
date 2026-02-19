# db/models.py
"""
Database Models – Architecture Document Section 5.1.

SQLAlchemy 2.0+ declarative models matching the Supabase schema design.
Each table maps directly to the architecture specification.

Uses:
  - Mapped column types with proper PostgreSQL types
  - Server-default UUIDs via gen_random_uuid()
  - JSONB for flexible nested data (skills, budget, client_info, evaluation)
  - Proper foreign keys and unique constraints for deduplication
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Base class for all ORM models."""

    pass


class Job(Base):
    """
    Job posting – Architecture Section 5.1 (jobs table).

    Stores fetched Upwork jobs with deduplication via upwork_id unique constraint.
    """

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    upwork_id: Mapped[str] = mapped_column(
        Text,
        unique=True,
        nullable=False,
        index=True,
        doc="Upwork job posting ID for deduplication",
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    skills: Mapped[dict | list] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        doc="Required skills from posting",
    )
    category: Mapped[str] = mapped_column(
        Text,
        nullable=True,
        doc="Job category",
    )
    budget: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        doc="Budget details (fixed/hourly, range)",
    )
    client_info: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        doc="Client rating, spend history, location",
    )
    is_match: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        doc="Binary match flag from Gemini evaluation",
    )
    evaluation: Mapped[dict | None] = mapped_column(
        JSONB,
        nullable=True,
        doc="Full Gemini evaluation response (raw JSON for auditability)",
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="new",
        doc="new / matched / proposed / skipped",
    )
    job_url: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        doc="Direct Upwork job URL (from ciphertext)",
    )
    total_applicants: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        doc="Number of proposals at time of fetch",
    )
    published_date_time: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        doc="Upwork publish timestamp (ISO-8601)",
    )
    relevance: Mapped[dict | None] = mapped_column(
        JSONB,
        nullable=True,
        doc="Upwork relevance metrics (effectiveCandidates, hoursInactive, etc.)",
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        doc="When job was fetched from Upwork",
    )

    # Relationships
    proposals: Mapped[list[Proposal]] = relationship(back_populates="job", cascade="all, delete-orphan")


class Proposal(Base):
    """
    Proposal – Architecture Section 5.1 (proposals table).

    Stores AI-drafted proposals linked to jobs.
    """

    __tablename__ = "proposals"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    cover_letter: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        doc="AI-drafted cover letter (editable)",
    )
    proposed_rate: Mapped[float] = mapped_column(
        Numeric(10, 2),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="draft",
        doc="draft / approved / submitted / accepted / rejected",
    )
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="When submitted to Upwork",
    )

    # Relationships
    job: Mapped[Job] = relationship(back_populates="proposals")


class Contract(Base):
    """
    Contract – Architecture Section 5.1 (contracts table).
    """

    __tablename__ = "contracts"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    upwork_contract_id: Mapped[str] = mapped_column(
        Text,
        unique=True,
        nullable=False,
        index=True,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    client_name: Mapped[str] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="active",
        doc="active / paused / completed / cancelled",
    )
    hourly_rate: Mapped[float | None] = mapped_column(Numeric(10, 2), nullable=True)
    total_earned: Mapped[float | None] = mapped_column(Numeric(12, 2), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class Message(Base):
    """
    Message – Architecture Section 5.1 (messages table).
    """

    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    upwork_thread_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    sender: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    notified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        doc="Whether Slack notification was sent",
    )


class KeyValue(Base):
    """Simple key-value store for persisting tokens and config across restarts."""

    __tablename__ = "key_value"

    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
