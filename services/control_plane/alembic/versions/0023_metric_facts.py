"""stored facts and sync state for the platform metrics

Revision ID: 0023_metric_facts
Revises: 0022_f2dq_table_samples_switch
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0023_metric_facts"
down_revision = "0022_f2dq_table_samples_switch"
branch_labels = None
depends_on = None

SCHEMA = "control_plane"


def upgrade() -> None:
    op.create_table(
        "airflow_dag",
        sa.Column("dag_id", sa.String(250), nullable=False),
        sa.Column("is_paused", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("has_import_errors", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_stale", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("missing_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("missed_listings", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("resync_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.PrimaryKeyConstraint("dag_id"),
        schema=SCHEMA,
    )
    op.create_table(
        "airflow_dag_run_fact",
        sa.Column("dag_id", sa.String(250), nullable=False),
        sa.Column("run_id", sa.String(250), nullable=False),
        sa.Column("state", sa.String(50), nullable=True),
        sa.Column("start_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_seconds", sa.Float(), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("dag_id", "run_id"),
        schema=SCHEMA,
    )
    op.create_table(
        "airflow_task_instance_fact",
        sa.Column("dag_id", sa.String(250), nullable=False),
        sa.Column("run_id", sa.String(250), nullable=False),
        sa.Column("task_id", sa.String(250), nullable=False),
        sa.Column("map_index", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(50), nullable=True),
        sa.Column("try_number", sa.Integer(), nullable=True),
        sa.Column("start_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("queued_when", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration", sa.Float(), nullable=True),
        sa.Column("queue_wait_seconds", sa.Float(), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("dag_id", "run_id", "task_id", "map_index"),
        schema=SCHEMA,
    )
    op.create_table(
        "cicd_workflow_fact",
        sa.Column("uid", sa.String(64), nullable=False),
        sa.Column("name", sa.String(253), nullable=False),
        sa.Column("template", sa.String(253), nullable=False),
        sa.Column("phase", sa.String(32), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_seconds", sa.Float(), nullable=True),
        sa.Column("missing_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("uid"),
        schema=SCHEMA,
    )
    op.create_table(
        "platform_sync_state",
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("watermark", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pass_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pass_lower_bound", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pass_cursor", sa.Text(), nullable=True),
        sa.Column("slice_index", sa.Integer(), nullable=True),
        sa.Column("slice_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("loaded_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("initial_done", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("observed_total", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("source"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_control_plane_airflow_dag_run_fact_start_date",
        "airflow_dag_run_fact",
        ["start_date"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_control_plane_airflow_task_instance_fact_start_date",
        "airflow_task_instance_fact",
        ["start_date"],
        schema=SCHEMA,
    )
    op.create_index(
        "ix_control_plane_cicd_workflow_fact_started_at",
        "cicd_workflow_fact",
        ["started_at"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_control_plane_cicd_workflow_fact_started_at", table_name="cicd_workflow_fact", schema=SCHEMA)
    op.drop_index(
        "ix_control_plane_airflow_task_instance_fact_start_date",
        table_name="airflow_task_instance_fact",
        schema=SCHEMA,
    )
    op.drop_index("ix_control_plane_airflow_dag_run_fact_start_date", table_name="airflow_dag_run_fact", schema=SCHEMA)
    op.drop_table("platform_sync_state", schema=SCHEMA)
    op.drop_table("cicd_workflow_fact", schema=SCHEMA)
    op.drop_table("airflow_task_instance_fact", schema=SCHEMA)
    op.drop_table("airflow_dag_run_fact", schema=SCHEMA)
    op.drop_table("airflow_dag", schema=SCHEMA)
