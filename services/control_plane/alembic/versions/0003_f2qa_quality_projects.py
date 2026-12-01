"""f2qa_quality_projects

Revision ID: 0003_f2qa_quality_projects
Revises: 0002_dcdq_metadata
Create Date: 2026-09-15

Adds the two F2QA (Fast2Dev Data Quality) tables that back the new
``/api/quality/*`` surface:

* ``quality_projects``  — one row per dbt project registered for quality,
  populated from ``/data/projects/<name>/dbt_project.yml`` by
  ``app.services.quality.registry.ProjectRegistry`` at startup.
* ``quality_runs``     — append-only audit log of every regeneration attempt
  (cron, manual, api, startup).

The schema lives in ``control_plane`` like every other control-plane model.
"""
from alembic import op
import sqlalchemy as sa


revision = "0003_f2qa_quality_projects"
down_revision = "0002_dcdq_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "quality_projects",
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
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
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
            server_default=sa.text("'0 6 * * *'"),
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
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
        sa.UniqueConstraint("name", name="uq_quality_projects_name"),
        schema="control_plane",
    )
    op.create_index(
        "ix_quality_projects_enabled",
        "quality_projects",
        ["enabled"],
        schema="control_plane",
    )

    op.create_table(
        "quality_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "project_id",
            sa.Integer,
            sa.ForeignKey(
                "control_plane.quality_projects.id",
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
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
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
        schema="control_plane",
    )
    op.create_index(
        "ix_quality_runs_project_started",
        "quality_runs",
        ["project_id", "started_at"],
        schema="control_plane",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_quality_runs_project_started",
        table_name="quality_runs",
        schema="control_plane",
    )
    op.drop_table("quality_runs", schema="control_plane")
    op.drop_index(
        "ix_quality_projects_enabled",
        table_name="quality_projects",
        schema="control_plane",
    )
    op.drop_table("quality_projects", schema="control_plane")