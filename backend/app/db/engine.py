"""Async SQLAlchemy engine factory.

Phase 1 only uses the engine for readiness checks; ORM models and Alembic
migrations are introduced in Phase 2 (see docs/03-database-schema.md).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings


def to_async_dsn(dsn: str) -> str:
    """Normalise ``postgresql://`` / ``postgres://`` DSNs to the asyncpg driver."""
    for prefix in ("postgresql+asyncpg://", "postgresql://", "postgres://"):
        if dsn.startswith(prefix):
            return "postgresql+asyncpg://" + dsn[len(prefix) :]
    raise ValueError("database_url must be a PostgreSQL DSN")


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        to_async_dsn(settings.database_url.get_secret_value()),
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=10,
        pool_recycle=1800,
    )
