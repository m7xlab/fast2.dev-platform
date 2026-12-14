"""F2DC (fast2.dev Data Catalog) ORM models.

Two tables back the new ``/api/f2dc/*`` surface:

* ``f2dc_projects`` — one row per dbt project registered for catalog,
  populated from the filesystem (``/data/projects/<name>/dbt_project.yml``)
  by ``app.services.catalog.registry.CatalogRegistry`` at startup, and
  from the ``POST /scan`` endpoint thereafter. The summary metrics
  (``model_count``, ``column_count``, ``has_erd``, ``last_built_at``,
  ``last_built_size_bytes``) are computed by scanning each project's
  ``target/manifest.json`` + ``target/catalog.json`` + ``target/site/``.

* ``f2dc_builds``  — append-only audit log of every regeneration attempt
  (manual, cron, or API). Mirrors the f2dq ``QualityRun`` style.

Class names retain the ``Catalog*`` prefix (``CatalogProject``,
``CatalogBuild``) for import stability — only the underlying SQL table
names use the ``f2dc_`` prefix via the Alembic migration
``0005_f2dc_initial``. The schema itself stays in ``control_plane`` like
every other control-plane model (see ``app/db.py`` ``SCHEMA_NAME``).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    BigInteger,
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


class CatalogProject(Base):
    __tablename__ = "f2dc_projects"
    __table_args__ = (
        UniqueConstraint("name", name="uq_f2dc_projects_name"),
        Index("ix_f2dc_projects_enabled", "enabled"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # dbt project name as it lives on disk under /data/projects/<name>/.
    # 120 chars matches dbt's own project-name limit and keeps URL paths sane.
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    # Absolute path inside the pod filesystem. Always ``/data/projects/<name>``
    # in production; the column is denormalised so we don't have to re-derive
    # it on every list call.
    path: Mapped[str] = mapped_column(String(255))

    # --- Last build bookkeeping ---------------------------------------------
    # ``last_status`` vocabulary (mirrors the f2dq runner):
    #   "never"     — registered, never regenerated
    #   "idle"      — built at least once; no run in flight
    #   "running"   — a regeneration is in flight (set by the runner)
    #   "success"   — the most recent regeneration finished without error
    #   "error"     — the most recent regeneration failed; see ``last_error``
    last_build_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_status: Mapped[str] = mapped_column(
        String(20), default="never", server_default="never"
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # --- Schedule (DORMANT — kept for schema stability only) ---------------
    # f2dc scheduling was removed (product decision): the catalog is
    # regenerated on every CI sync + manual "Run now", so a cron schedule
    # just re-ran the same build. No APScheduler job is installed for f2dc
    # (``app/services/catalog/scheduler.py`` only purges legacy
    # ``f2dc-regen:*`` jobs at boot) and PATCH /settings answers 410.
    # Columns left in place — no migration needed; nothing reads them.
    cron: Mapped[str] = mapped_column(
        String(60), default="0 5 * * *", server_default="0 5 * * *"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )
    schedule_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )

    # --- Entity-relationship diagram switch --------------------------------
    # When false the catalog build skips the ERD and the viewer hides it.
    erd_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )

    # --- Summary metrics (computed at build time by the registry) ----------
    # ``model_count`` is the count of ``model.*`` unique_ids in
    # ``target/manifest.json``; ``column_count`` is the sum of
    # ``node.columns`` keys across all models. ``has_erd`` flips to True
    # when ``target/site/erd/`` (or the equivalent dbdocs ERD payload key)
    # is present after a build. ``last_built_size_bytes`` is the total
    # size of ``target/site/`` as of the last build (so the SPA can show
    # "site weight: 12 MB" without re-walking the FS on every list call).
    model_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    column_count: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0"
    )
    has_erd: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    last_built_size_bytes: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    builds: Mapped[list["CatalogBuild"]] = relationship(
        "CatalogBuild",
        back_populates="project",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class CatalogBuild(Base):
    __tablename__ = "f2dc_builds"
    __table_args__ = (
        Index("ix_f2dc_builds_project_started", "project_id", "started_at"),
        {"schema": SCHEMA_NAME},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey(f"{SCHEMA_NAME}.f2dc_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Same vocabulary as ``CatalogProject.last_status`` minus "never" and
    # "idle" (a build that's never finished isn't a real build yet).
    status: Mapped[str] = mapped_column(
        String(20), default="running", server_default="running"
    )
    # One of: "cron" (scheduled APScheduler fire), "manual" (POST endpoint),
    # "api" (programmatic), "startup" (lifespan boot).
    trigger: Mapped[str] = mapped_column(
        String(20), default="manual", server_default="manual"
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    project: Mapped[CatalogProject] = relationship(
        "CatalogProject", back_populates="builds"
    )


__all__ = ["CatalogProject", "CatalogBuild"]