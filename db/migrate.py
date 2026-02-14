# db/migrate.py
"""
Database Migration Script – Architecture Document Section 5.

Standalone script to create all tables in Supabase.
Run this once during initial setup (Architecture Section 11, Step 2).

Usage:
    python -m app.db.migrate

This uses SQLAlchemy's create_all, which is idempotent (safe to run multiple times).
For production migrations, consider adding Alembic.
"""

from __future__ import annotations

import asyncio

from config import get_settings
from db.client import Database
from log import setup_logging, get_logger

log = get_logger(__name__)


async def migrate() -> None:
    setup_logging()
    settings = get_settings()
    db = Database(settings)
    log.info("migration_start")
    await db.create_tables()
    # Add new columns to existing tables (safe for already-updated DBs)
    async with db.engine.begin() as conn:
        await conn.run_sync(_add_published_at_if_missing)
    await db.close()
    log.info("migration_complete")


def _add_published_at_if_missing(conn) -> None:
    """Add jobs.published_at column if it does not exist (e.g. existing DBs)."""
    from sqlalchemy import text
    conn.execute(text(
        "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ NULL"
    ))


if __name__ == "__main__":
    asyncio.run(migrate())
