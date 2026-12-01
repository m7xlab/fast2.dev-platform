"""F2DC (fast2.dev Data Catalog) cron-job cleanup.

f2dc scheduling was REMOVED (product decision): the catalog is
regenerated automatically on every CI sync of the dbt project
(``POST /api/ci/projects/{name}/sync`` → ``runner.regenerate(trigger='ci')``)
and on demand via the manual "Run now" button — a cron schedule just
re-ran the same build. Only f2dq (data quality) still schedules daily
metric/anomaly computation (``app/services/quality/scheduler.py``).

This module now only *purges* the ``f2dc-regen:*`` APScheduler jobs that
older releases installed. The jobstore is Postgres-backed, so
those jobs would survive pod restarts and keep firing unless we remove
them once at boot.
"""
from __future__ import annotations

import logging

from app.services.scheduler import get_scheduler

logger = logging.getLogger("control_plane.f2dc.scheduler")


JOB_ID_PREFIX = "f2dc-regen:"


def purge_cron_jobs() -> dict[str, int]:
    """Remove every leftover ``f2dc-regen:*`` job from the scheduler.

    Idempotent boot-time cleanup; safe to call when no jobs exist.
    Returns a small dict so the lifespan log line tells the operator how
    many stale jobs were dropped.
    """
    scheduler = get_scheduler()
    removed = 0
    for job in scheduler.get_jobs():
        if not job.id.startswith(JOB_ID_PREFIX):
            continue
        job.remove()
        removed += 1
        logger.info("removed stale f2dc cron job %s", job.id)
    logger.info("f2dc scheduler purge: removed=%s", removed)
    return {"removed": removed}
