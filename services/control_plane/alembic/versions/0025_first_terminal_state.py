"""freeze the first terminal state of Airflow runs and task instances

Revision ID: 0025_first_terminal_state
Revises: 0024_airflow_dag_is_e2e
Create Date: 2026-12-02

(Revision id kept <=32 chars to fit alembic's version_num varchar(32) column.)

Adds a write-once ``first_terminal_state`` column to the DAG run and task instance facts.
It records the state a run or task was first seen to finish in (success/failed), so a later
manual "mark success" in Airflow cannot rewrite the month's reliability history. Existing rows
are seeded from their current terminal state as a best-effort starting point.
"""
from alembic import op
import sqlalchemy as sa

revision = "0025_first_terminal_state"
down_revision = "0024_airflow_dag_is_e2e"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"
_RUN_TERMINAL = ("success", "failed")
_TASK_TERMINAL = ("success", "failed", "upstream_failed")


def _add(table: str, terminal: tuple[str, ...]) -> None:
    op.add_column(table, sa.Column("first_terminal_state", sa.String(length=50), nullable=True), schema=SCHEMA)
    t = sa.table(table, sa.column("state", sa.String), sa.column("first_terminal_state", sa.String), schema=SCHEMA)
    op.execute(t.update().where(t.c.state.in_(terminal)).values(first_terminal_state=t.c.state))


def upgrade() -> None:
    _add("airflow_dag_run_fact", _RUN_TERMINAL)
    _add("airflow_task_instance_fact", _TASK_TERMINAL)


def downgrade() -> None:
    op.drop_column("airflow_task_instance_fact", "first_terminal_state", schema=SCHEMA)
    op.drop_column("airflow_dag_run_fact", "first_terminal_state", schema=SCHEMA)
