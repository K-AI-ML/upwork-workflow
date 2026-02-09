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
    await db.close()
    log.info("migration_complete")


if __name__ == "__main__":
    asyncio.run(migrate())
