"""Drop legacy DCDQ metadata tables

Revision ID: 0021_drop_dcdq_metadata
Revises: 0020_home_tiles
Create Date: 2026-11-25
"""
from alembic import op
import sqlalchemy as sa

revision = "0021_drop_dcdq_metadata"
down_revision = "0020_home_tiles"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"
TABLES = ("data_catalog_metadata", "data_quality_metadata")


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.{table} CASCADE")


def downgrade() -> None:
    for table in TABLES:
        op.create_table(
            table,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("dbt_project_name", sa.String(255), nullable=False, unique=True, index=True),
            schema=SCHEMA,
        )
