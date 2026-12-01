"""F2DQ (fast2.dev Data Quality) ORM models (formerly ``f2qa``).

Two tables back the new ``/api/f2dq/*`` surface (and its legacy
``/api/quality/*`` alias):

* ``f2dq_projects``  — one row per dbt project enrolled for quality.
  Populated from the filesystem when ``/data/projects/<name>/`` has
  ``dbt_project.yml`` **and** a truthy ``DATA_QUALITY`` flag in
  ``dbt_airflow_variables.yml`` (see ``app.services.quality.eligibility``),
  by ``ProjectRegistry`` at startup / ``POST /scan``.
* ``f2dq_runs``      — append-only audit log of every regeneration attempt
  (manual, cron, or API). Mirrors the legacy DCDQ metadata-collector log
  style: started_at, finished_at, status, trigger, error_message.

Class names retain the ``Quality*`` prefix (``QualityProject``,
``QualityRun``) for import stability — only the underlying SQL table
names change via the Alembic migration
``0004_rename_quality_to_f2dq``. The schema itself stays in
``control_plane`` like every other control-plane model
(see ``app/db.py`` ``SCHEMA_NAME``).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, SCHEMA_NAME


class QualityProject(Base):
    __tablename__ = "f2dq_projects"
    __table_args__ = (
        UniqueConstraint("name", name="uq_f2dq_projects_name"),
        Index("ix_f2dq_projects_enabled", "enabled"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # dbt project name as it lives on disk under /data/projects/<name>/.
    # 120 chars matches dbt's own project-name limit (dbt-core raises at 256
    # but 120 keeps the URL paths sane).
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    # Absolute path inside the pod filesystem. Always ``/data/projects/<name>``
    # in production; the column is denormalised so we don't have to re-derive
    # it on every list call.
    path: Mapped[str] = mapped_column(String(255))

    # Last run bookkeeping. ``last_status`` is one of:
    #   "never"     — registered, never regenerated
    #   "running"   — a regeneration is in flight (set by the runner)
    #   "success"   — the most recent regeneration finished without error
    #   "error"     — the most recent regeneration failed; see ``last_error``
    #   "waiting_for_data" — f2dq warehouse tables not built yet; ``last_error``
    #                 holds the human message (not an error, never notified)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status: Mapped[str] = mapped_column(String(20), default="never", server_default="never")
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Per-project cron expression (5-field cron string). APScheduler parses
    # with ``CronTrigger.from_crontab(expr, timezone="UTC")``. Default is
    # 6 AM UTC daily — the most common cadence for warehouse freshness.
    cron: Mapped[str] = mapped_column(String(60), default="0 6 * * *", server_default="0 6 * * *")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # SCHEDULE switch — independent of ``enabled`` (which is the
    # enrollment flag the filesystem sync owns). ``False`` removes the
    # APScheduler cron job so the project only regenerates via a manual
    # "Run now" trigger; the project stays listed. Edited through
    # PATCH /api/f2dq/projects/<name>/settings (Admin only).
    schedule_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    table_samples_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")

    # --- Summary metrics (computed from the f2dq report JSONs) -------------
    # ``alert_count`` / ``schema_drift_count`` / ``test_count`` back the
    # ProjectCard counters. Written by the post-regen hook in
    # ``app.services.quality.runner`` and by the post-boot background
    # metrics refresh (``ProjectRegistry.refresh_all_metrics``); the
    # list/detail endpoints serve these DB columns so request paths never    # parse report JSON at scale.
    alert_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    schema_drift_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    test_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # ``noload`` — list/get project endpoints must stay cheap. Eager
    # ``selectin`` pulled every historical ``f2dq_runs`` row on every
    # ``select(QualityProject)``, which contended with homepage DB
    # fan-out under the pod's 300m CPU limit.
    runs: Mapped[list["QualityRun"]] = relationship(
        "QualityRun",
        back_populates="project",
        cascade="all, delete-orphan",
        lazy="noload",
    )


class QualityRun(Base):
    __tablename__ = "f2dq_runs"
    __table_args__ = (
        Index("ix_f2dq_runs_project_started", "project_id", "started_at"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA_NAME}.f2dq_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Same vocabulary as ``QualityProject.last_status`` minus "never"
    # (a run that's never finished isn't a real run yet).
    status: Mapped[str] = mapped_column(String(20), default="running", server_default="running")
    # One of: "cron" (scheduled APScheduler fire), "manual" (POST endpoint),
    # "api" (programmatic), "startup" (lifespan boot).
    trigger: Mapped[str] = mapped_column(String(20), default="manual", server_default="manual")
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    project: Mapped[QualityProject] = relationship("QualityProject", back_populates="runs")


__all__ = ["QualityProject", "QualityRun"]