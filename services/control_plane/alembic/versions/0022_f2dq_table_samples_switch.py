"""Data Quality: per-project switch for table samples

Revision ID: 0022_f2dq_table_samples_switch
Revises: 0021_drop_dcdq_metadata
Create Date: 2026-11-27
"""
from alembic import op
import sqlalchemy as sa

revision = "0022_f2dq_table_samples_switch"
down_revision = "0021_drop_dcdq_metadata"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.add_column(
        "f2dq_projects",
        sa.Column("table_samples_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("f2dq_projects", "table_samples_enabled", schema=SCHEMA)
