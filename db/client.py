# db/client.py
"""
Database Client – Architecture Document Section 5.

Async SQLAlchemy 2.0 engine and session factory for Supabase PostgreSQL.
Uses psycopg3 (postgresql+psycopg://) so standard Supabase URLs work directly.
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
        # Supabase session pooler (port 6543) runs PgBouncer in transaction
        # mode, which does not support prepared statements.  Tell psycopg to
        # skip the prepare step so every query goes through the simple or
        # extended-query protocol without server-side statement caching.
        connect_args: dict = {"prepare_threshold": None}

        self._engine: AsyncEngine = create_async_engine(
            settings.database_url,
            echo=False,
            pool_size=5,
            max_overflow=2,
            pool_pre_ping=True,
            connect_args=connect_args,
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
