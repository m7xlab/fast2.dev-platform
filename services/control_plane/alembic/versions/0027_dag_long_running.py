"""long-running flag on Airflow DAGs

Revision ID: 0027_dag_long_running
Revises: 0026_f2dc_erd_enabled
Create Date: 2026-12-15

(Revision id kept <=32 chars to fit alembic's version_num varchar(32) column.)

Adds ``is_long_running`` to ``airflow_dag``. It is set from the DAG tag
``long-running`` on the next DAG listing; such DAGs are not held to the fixed
run-time alert limit.
"""
from alembic import op
import sqlalchemy as sa

revision = "0027_dag_long_running"
down_revision = "0026_f2dc_erd_enabled"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.add_column(
        "airflow_dag",
        sa.Column("is_long_running", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("airflow_dag", "is_long_running", schema=SCHEMA)
