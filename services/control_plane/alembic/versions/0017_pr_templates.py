"""editable PR description templates

Revision ID: 0017_pr_templates
Revises: 0016_streaming_pipelines
Create Date: 2026-11-20
"""
from alembic import op
import sqlalchemy as sa

revision = "0017_pr_templates"
down_revision = "0016_streaming_pipelines"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "pr_templates",
        sa.Column("kind", sa.String(32), primary_key=True),
        sa.Column("mode", sa.String(16), nullable=False, server_default="smart"),
        sa.Column("body_template", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("updated_by", sa.String(255), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("pr_templates", schema=SCHEMA)
