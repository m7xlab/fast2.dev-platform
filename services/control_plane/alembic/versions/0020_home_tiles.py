"""Landing page tiles: one layout row per user (tile order + hidden tiles)

Revision ID: 0020_home_tiles
Revises: 0019_home_layouts
Create Date: 2026-11-22
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0020_home_tiles"
down_revision = "0019_home_layouts"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.drop_table("home_widget_settings", schema=SCHEMA)
    op.drop_table("home_role_presets", schema=SCHEMA)
    for column in ("preset", "watchlist", "muted_insights", "last_seen_at"):
        op.drop_column("user_home_layouts", column, schema=SCHEMA)
    op.alter_column("user_home_layouts", "widgets", new_column_name="tile_order", schema=SCHEMA)
    op.add_column("user_home_layouts",
                  sa.Column("hidden", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
                  schema=SCHEMA)


def downgrade() -> None:
    op.drop_column("user_home_layouts", "hidden", schema=SCHEMA)
    op.alter_column("user_home_layouts", "tile_order", new_column_name="widgets", schema=SCHEMA)
    op.add_column("user_home_layouts", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True), schema=SCHEMA)
    op.add_column("user_home_layouts", sa.Column("muted_insights", postgresql.JSONB(), nullable=False,
                                                 server_default=sa.text("'[]'::jsonb")), schema=SCHEMA)
    op.add_column("user_home_layouts", sa.Column("watchlist", postgresql.JSONB(), nullable=False,
                                                 server_default=sa.text("'[]'::jsonb")), schema=SCHEMA)
    op.add_column("user_home_layouts", sa.Column("preset", sa.String(32), nullable=True), schema=SCHEMA)
    op.create_table(
        "home_role_presets",
        sa.Column("preset", sa.String(32), primary_key=True),
        sa.Column("widgets", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )
    op.create_table(
        "home_widget_settings",
        sa.Column("widget_id", sa.String(64), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )
