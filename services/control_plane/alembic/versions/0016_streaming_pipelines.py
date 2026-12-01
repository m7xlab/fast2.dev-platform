"""data streaming: pipelines table and sidebar modules

Revision ID: 0016_streaming_pipelines
Revises: 0015_builtin_link_overrides
Create Date: 2026-11-11
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0016_streaming_pipelines"
down_revision = "0015_builtin_link_overrides"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"

MODULES = [
    ("streaming-init", "Data Streaming Initialization", "Platform", "Waves", 35, True, "/data-streaming/init", "spa-route"),
    ("streaming", "Data Streaming", "Insights", "Waves", 15, True, "/data-streaming", "iframe"),
]


def upgrade() -> None:
    op.create_table(
        "streaming_pipelines",
        sa.Column("name", sa.String(63), primary_key=True),
        sa.Column("description", sa.String(500), nullable=True),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("source_config", postgresql.JSONB(), nullable=False),
        sa.Column("sink_type", sa.String(32), nullable=False),
        sa.Column("sink_config", postgresql.JSONB(), nullable=False),
        sa.Column("job_id", sa.String(32), nullable=True),
        sa.Column("desired_state", sa.String(16), nullable=False, server_default=sa.text("'stopped'")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("updated_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        schema=SCHEMA,
    )
    modules = sa.table(
        "modules",
        sa.column("key", sa.String),
        sa.column("label", sa.String),
        sa.column("section", sa.String),
        sa.column("icon", sa.String),
        sa.column("sort_order", sa.Integer),
        sa.column("default_enabled", sa.Boolean),
        sa.column("path", sa.String),
        sa.column("kind", sa.String),
        schema=SCHEMA,
    )
    op.bulk_insert(
        modules,
        [
            dict(zip(("key", "label", "section", "icon", "sort_order", "default_enabled", "path", "kind"), row))
            for row in MODULES
        ],
    )


def downgrade() -> None:
    op.execute(f"DELETE FROM {SCHEMA}.modules WHERE key IN ('streaming-init', 'streaming')")
    op.drop_table("streaming_pipelines", schema=SCHEMA)
