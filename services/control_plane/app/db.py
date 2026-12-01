"""Async SQLAlchemy engine + session factory.

The control-plane service owns its own Postgres schema (``control_plane``)
inside the platform Postgres. All ORM models inherit from ``Base`` and
explicitly set ``__table_args__ = {"schema": "control_plane"}``.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


SCHEMA_NAME = "control_plane"


class Base(DeclarativeBase):
    """Declarative base. All ORM models inherit from this."""


def _build_engine() -> AsyncEngine:
    # Pool sizes are env-driven (``DB_POOL_SIZE``,
    # ``DB_MAX_OVERFLOW``, ``DB_POOL_TIMEOUT``); defaults are
    # (20, 30, 10s) so a multi-replica deployment can serve
    # ~50 concurrent SPA tabs without overflowing the pool.
    return create_async_engine(
        settings.db_dsn,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=1800,
        future=True,
        echo=settings.app_env == "development",
    )


engine: AsyncEngine = _build_engine()
SessionLocal = async_sessionmaker(
    bind=engine,
    expire_on_commit=False,
    class_=AsyncSession,
)


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency that yields an AsyncSession per request."""
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Programmatic session context manager (for APScheduler jobs etc.)."""
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def ensure_schema() -> None:
    """Idempotent CREATE SCHEMA control_plane IF NOT EXISTS (Stage 2 migration runner)."""
    async with engine.begin() as conn:
        from sqlalchemy import text

        await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA_NAME}"'))
