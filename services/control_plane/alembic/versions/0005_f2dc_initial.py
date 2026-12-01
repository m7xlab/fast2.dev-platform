"""f2dc_initial

Revision ID: 0005_f2dc_initial
Revises: 0004_rename_quality_to_f2dq
Create Date: 2026-09-16

f2dc (fast2.dev Catalog) — initial schema for the new
``/api/f2dc/*`` surface (fork of the upstream ``dbdocs`` MIT-licensed
Python CLI). This migration is INDEPENDENT of the f2dq rename —
``0004_rename_quality_to_f2dq`` only touched the ``f2dq_projects`` /
``f2dq_runs`` tables; the f2dc catalog has its own pair of tables.

Adds the two tables that back ``/api/f2dc/*``:

* ``f2dc_projects`` — one row per dbt project registered for catalog,
  populated from ``/data/projects/<name>/dbt_project.yml`` by
  ``app.services.catalog.registry.CatalogRegistry`` at startup.

  Summary metric columns (model_count, column_count, has_erd,
  last_built_size_bytes) are computed at build time by scanning each
  project's ``target/manifest.json`` + ``target/site/`` after a
  successful ``dbdocs generate``.

* ``f2dc_builds`` — append-only audit log of every regeneration attempt
  (cron, manual, api, startup). Mirrors the f2dq ``QualityRun`` style
  (started_at, finished_at, status, trigger, error_message).

The schema lives in ``control_plane`` like every other control-plane
model.
"""
from alembic import op
import sqlalchemy as sa


revision = "0005_f2dc_initial"
down_revision = "0004_rename_quality_to_f2dq"
branch_labels = None
depends_on = None


SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "f2dc_projects",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "name",
            sa.String(120),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "path",
            sa.String(255),
            nullable=False,
        ),
        sa.Column("last_build_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_status",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'never'"),
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "cron",
            sa.String(60),
            nullable=False,
            server_default=sa.text("'0 5 * * *'"),
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        # --- Summary metric columns (refreshed after each successful build) ---
        sa.Column(
            "model_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "column_count",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "has_erd",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "last_built_size_bytes",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint("name", name="uq_f2dc_projects_name"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_f2dc_projects_enabled",
        "f2dc_projects",
        ["enabled"],
        schema=SCHEMA,
    )

    op.create_table(
        "f2dc_builds",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey(
                f"{SCHEMA}.f2dc_projects.id",
                ondelete="CASCADE",
            ),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column(
            "finished_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'running'"),
        ),
        sa.Column(
            "trigger",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'manual'"),
        ),
        sa.Column("error_message", sa.Text(), nullable=True),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_f2dc_builds_project_started",
        "f2dc_builds",
        ["project_id", "started_at"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_f2dc_builds_project_started",
        table_name="f2dc_builds",
        schema=SCHEMA,
    )
    op.drop_table("f2dc_builds", schema=SCHEMA)
    op.drop_index(
        "ix_f2dc_projects_enabled",
        table_name="f2dc_projects",
        schema=SCHEMA,
    )
    op.drop_table("f2dc_projects", schema=SCHEMA)