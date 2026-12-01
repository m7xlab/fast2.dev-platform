"""Personal landing page: widget switches, role presets, user layouts

Revision ID: 0019_home_layouts
Revises: 0018_f2dq_notifications
Create Date: 2026-11-22
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0019_home_layouts"
down_revision = "0018_f2dq_notifications"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "home_widget_settings",
        sa.Column("widget_id", sa.String(64), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )
    op.create_table(
        "home_role_presets",
        sa.Column("preset", sa.String(32), primary_key=True),
        sa.Column("widgets", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )
    op.create_table(
        "user_home_layouts",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("preset", sa.String(32), nullable=True),
        sa.Column("widgets", postgresql.JSONB(), nullable=True),
        sa.Column("watchlist", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("muted_insights", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("user_home_layouts", schema=SCHEMA)
    op.drop_table("home_role_presets", schema=SCHEMA)
    op.drop_table("home_widget_settings", schema=SCHEMA)
