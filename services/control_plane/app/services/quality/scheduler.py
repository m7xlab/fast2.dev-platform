"""F2DQ per-project cron scheduler.

Adds / replaces APScheduler cron jobs that call
``runner.regenerate(name, trigger='cron')``. Lives on top of the existing
``app.services.scheduler.AsyncIOScheduler`` — we just
register more jobs on it.

Why not a fresh BackgroundScheduler? Two reasons:
  * Reuse the existing Postgres-backed jobstore so cron state survives
    pod restarts.
  * ``max_instances=1`` already on the parent scheduler prevents the same
    job from firing twice if a regeneration overlaps.

The runner's thread-pool still owns the actual subprocesses; the scheduler
just calls ``runner.regenerate(name, trigger='cron')`` and returns
immediately.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from apscheduler.triggers.cron import CronTrigger
from croniter import croniter
from sqlalchemy import select

from app.db import SessionLocal
from app.models.quality import QualityProject
from app.services.quality.eligibility import is_data_quality_enrolled
from app.services.quality.runner import get_runner
from app.services.scheduler import get_scheduler

logger = logging.getLogger("control_plane.f2dq.scheduler")


JOB_ID_PREFIX = "f2dq-regen:"


def _job_id(project_name: str) -> str:
    return f"{JOB_ID_PREFIX}{project_name}"


def _cron_job(project_name: str) -> None:
    """APScheduler target — calls the runner, ignores the future.

    APScheduler fires this on a worker thread; we don't await anything
    because the runner returns a Future immediately and runs in its own
    pool. We ``.add_done_callback`` only to log unexpected exceptions.
    """
    future = get_runner().regenerate(project_name, trigger="cron")

    def _log_done(fut) -> None:  # noqa: ANN001
        try:
            status = fut.result(timeout=1)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cron regen failed for %s: %s", project_name, exc)
            return
        logger.info(
            "cron regen for %s -> state=%s run_id=%s",
            project_name,
            status.state,
            status.run_id,
        )

    future.add_done_callback(_log_done)


def _validate_cron(expr: str) -> None:
    """Raise ``ValueError`` if ``expr`` is not a valid 5-field cron string."""
    if not expr or not isinstance(expr, str):
        raise ValueError("cron must be a non-empty string")
    if not croniter.is_valid(expr):
        raise ValueError(f"invalid cron expression: {expr!r}")


async def install_cron_jobs() -> dict[str, int]:
    """Sync the scheduler with the ``f2dq_projects`` table.

    * For every project that is enrolled (``enabled=True``), still
      ``DATA_QUALITY``-enrolled on disk AND whose schedule is switched
      on (``schedule_enabled=True``), ensure a job exists with the
      row's current ``cron`` expression.
    * For projects that are un-enrolled or schedule-disabled, remove
      the corresponding job (if any) — a disabled schedule means
      manual "Run now" triggers only.
    * Jobs for projects whose cron has changed are replaced.

    Returns a small dict so the lifespan log line tells the operator how
    many jobs ended up scheduled.
    """
    scheduler = get_scheduler()
    runner_status = {"added": 0, "replaced": 0, "removed": 0, "kept": 0}

    async with SessionLocal() as session:
        rows = (
            await session.execute(select(QualityProject))
        ).scalars().all()

    for row in rows:
        job_id = _job_id(row.name)
        existing = scheduler.get_job(job_id)

        enrolled = is_data_quality_enrolled(row.path)
        if not row.enabled or not enrolled or not row.schedule_enabled:
            if existing is not None:
                existing.remove()
                runner_status["removed"] += 1
                logger.info(
                    "removed cron job for %s project %s",
                    (
                        "schedule-disabled"
                        if row.enabled and enrolled and not row.schedule_enabled
                        else "disabled" if not row.enabled else "not-enrolled"
                    ),
                    row.name,
                )
            continue

        try:
            _validate_cron(row.cron)
        except ValueError as exc:
            logger.warning(
                "project %s has invalid cron %r (%s); skipping",
                row.name, row.cron, exc,
            )
            continue

        trigger = CronTrigger.from_crontab(row.cron, timezone="UTC")
        if existing is None:
            scheduler.add_job(
                _cron_job,
                trigger=trigger,
                id=job_id,
                name=f"f2dq regen {row.name}",
                replace_existing=True,
                misfire_grace_time=600,
                kwargs={"project_name": row.name},
            )
            runner_status["added"] += 1
            logger.info("added cron job for %s (%s)", row.name, row.cron)
        else:
            # If the cron expression changed, reschedule by replacing the job.
            existing_reschedule = False
            try:
                existing.reschedule(trigger=trigger)
                existing_reschedule = True
            except Exception:  # noqa: BLE001
                existing_reschedule = False
            if not existing_reschedule:
                existing.remove()
                scheduler.add_job(
                    _cron_job,
                    trigger=trigger,
                    id=job_id,
                    name=f"f2dq regen {row.name}",
                    replace_existing=True,
                    misfire_grace_time=600,
                    kwargs={"project_name": row.name},
                )
            runner_status["replaced" if existing_reschedule else "kept"] += 1

    logger.info("f2dq scheduler sync: %s", runner_status)
    return runner_status


async def reschedule_job(project_name: str, *, cron: Optional[str] = None,
                         enabled: Optional[bool] = None) -> dict[str, Any]:
    """Update one project's cron job; used by the PATCH /settings endpoint.

    Mirrors ``update_settings`` on the registry so the scheduler and DB
    never disagree about the cron expression.

    Reconciles against the row's post-update state: the job exists iff
    the project is enrolled (``enabled``) AND its schedule switch is on
    (``schedule_enabled``). ``enabled=False`` therefore means "schedule
    off → manual runs only" and removes the job; ``enabled=True``
    re-installs it with the row's (or the supplied) cron expression.
    ``schedule_enabled=False`` projects never get a job back — editing
    their cron only records it for when the schedule is switched on.
    """
    scheduler = get_scheduler()
    job_id = _job_id(project_name)

    if enabled is False:
        existing = scheduler.get_job(job_id)
        if existing is not None:
            existing.remove()
        return {"job_id": job_id, "state": "removed"}

    # Read the row AFTER the router persisted the change so the decision
    # (job or no job) reflects the new state, not the old one.
    row_cron: Optional[str] = None
    active: Optional[bool] = None
    async with SessionLocal() as session:
        row = (
            await session.execute(
                select(QualityProject).where(QualityProject.name == project_name)
            )
        ).scalar_one_or_none()
        if row is not None:
            row_cron = row.cron
            active = bool(row.enabled and row.schedule_enabled)

    if active is False:
        existing = scheduler.get_job(job_id)
        if existing is not None:
            existing.remove()
        return {"job_id": job_id, "state": "removed", "reason": "schedule disabled"}

    if cron is None:
        cron = row_cron
    if cron is None:
        # No row and no cron supplied — nothing to schedule (project
        # unknown to the registry and the caller only toggled enabled).
        return {"job_id": job_id, "state": "noop"}

    _validate_cron(cron)
    trigger = CronTrigger.from_crontab(cron, timezone="UTC")
    existing = scheduler.get_job(job_id)
    if existing is None:
        scheduler.add_job(
            _cron_job,
            trigger=trigger,
            id=job_id,
            name=f"f2dq regen {project_name}",
            replace_existing=True,
            misfire_grace_time=600,
            kwargs={"project_name": project_name},
        )
        return {"job_id": job_id, "state": "added", "cron": cron}
    try:
        existing.reschedule(trigger=trigger)
        return {"job_id": job_id, "state": "rescheduled", "cron": cron}
    except Exception:  # noqa: BLE001
        existing.remove()
        scheduler.add_job(
            _cron_job,
            trigger=trigger,
            id=job_id,
            name=f"f2dq regen {project_name}",
            replace_existing=True,
            misfire_grace_time=600,
            kwargs={"project_name": project_name},
        )
        return {"job_id": job_id, "state": "re-added", "cron": cron}