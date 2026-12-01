"""APScheduler wiring (Stage 9 will register jobs).

Idempotent: ``start_scheduler()`` is a no-op when already running.
"""
from __future__ import annotations

import logging
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from sqlalchemy import text

from app.config import settings
from app.db import SessionLocal

logger = logging.getLogger("control_plane.scheduler")

_scheduler: Optional[AsyncIOScheduler] = None


def _build_scheduler() -> AsyncIOScheduler:
    return AsyncIOScheduler(
        jobstores={
            "default": SQLAlchemyJobStore(
                url=settings.db_dsn_sync,
                tablename="apscheduler_jobs",
            )
        },
        job_defaults={
            "coalesce": True,
            "max_instances": 1,
            "misfire_grace_time": 30,
        },
        timezone="UTC",
    )


async def _acquire_advisory_lock() -> bool:
    """Acquire a Postgres advisory lock so multi-replica pods don't double-fire.

    Uses lock id 0x43504C53 ('CPLS') to avoid collisions.
    """
    lock_id = 0x43504C53
    async with SessionLocal() as s:
        res = await s.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": lock_id})
        return bool(res.scalar())


def start_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        return
    _scheduler = _build_scheduler()
    try:
        _scheduler.start()
    except Exception:
        # Defer if DB isn't ready (dev mode); the lifespan caller will log a warning.
        _scheduler = None
        raise
    logger.info("apscheduler started")


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None


def get_scheduler() -> AsyncIOScheduler:
    if _scheduler is None:
        raise RuntimeError("scheduler not started")
    return _scheduler
