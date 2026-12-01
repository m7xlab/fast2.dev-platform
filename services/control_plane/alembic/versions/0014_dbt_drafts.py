"""durable dbt config drafts

Revision ID: 0014_dbt_drafts
Revises: 0013_f2dq_summary_counts
Create Date: 2026-10-17

Phase 1 kept staged config edits in memory (lost on pod restart).
``control_plane.dbt_drafts`` mirrors the draft store so unpublished
edits survive restarts: one row per ``(project, actor, file_id)`` with
the resulting file text + the ``base_sha`` it was derived from.
"""
from alembic import op
import sqlalchemy as sa

revision = "0014_dbt_drafts"
down_revision = "0013_f2dq_summary_counts"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "dbt_drafts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project", sa.String(255), nullable=False, index=True),
        sa.Column("actor", sa.String(255), nullable=False, index=True),
        sa.Column("file_id", sa.String(64), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("base_sha", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False, server_default="patches"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("updated_ts", sa.Float(), nullable=True, server_default="0"),
        sa.UniqueConstraint("project", "actor", "file_id", name="uq_dbt_draft_key"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("dbt_drafts", schema=SCHEMA)
