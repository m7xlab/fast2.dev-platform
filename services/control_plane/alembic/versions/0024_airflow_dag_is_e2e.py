"""mark the Airflow DAGs that belong to the E2E group

Revision ID: 0024_airflow_dag_is_e2e
Revises: 0023_metric_facts
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0024_airflow_dag_is_e2e"
down_revision = "0023_metric_facts"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.add_column(
        "airflow_dag",
        sa.Column("is_e2e", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("airflow_dag", "is_e2e", schema=SCHEMA)
