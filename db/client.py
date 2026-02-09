# db/client.py
"""
Database Client – Architecture Document Section 5.

Async SQLAlchemy 2.0 engine and session factory for Supabase PostgreSQL.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from config import Settings
from db.models import Base
from log import get_logger

log = get_logger(__name__)


class Database:
    """Manages the async SQLAlchemy engine and session factory."""

    def __init__(self, settings: Settings) -> None:
        self._engine: AsyncEngine = create_async_engine(
            settings.database_url,
            echo=False,
            pool_size=5,
            max_overflow=2,
            pool_pre_ping=True,
        )
        self._session_factory = async_sessionmaker(
            self._engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        log.info("database_engine_created")

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    def session(self) -> AsyncSession:
        """Create a new async session. Use as async context manager."""
        return self._session_factory()

    async def create_tables(self) -> None:
        """Create all tables (for initial setup / dev). Idempotent."""
        async with self._engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        log.info("database_tables_created")

    async def close(self) -> None:
        """Dispose of the engine and connection pool."""
        await self._engine.dispose()
        log.info("database_engine_closed")
