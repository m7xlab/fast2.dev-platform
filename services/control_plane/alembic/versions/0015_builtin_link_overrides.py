"""admin overrides for built-in external links

Revision ID: 0015_builtin_link_overrides
Revises: 0014_dbt_drafts
Create Date: 2026-11-11
"""
from alembic import op
import sqlalchemy as sa

revision = "0015_builtin_link_overrides"
down_revision = "0014_dbt_drafts"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "builtin_link_overrides",
        sa.Column("path", sa.String(128), primary_key=True),
        sa.Column("url", sa.String(1024), nullable=False),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("builtin_link_overrides", schema=SCHEMA)
