"""Stored facts behind the platform metrics.

``airflow_dag``                  DAGs seen in the Airflow listing, with removal bookkeeping.
``airflow_dag_run_fact``         one row per DAG run inside the history window.
``airflow_task_instance_fact``   one row per task instance inside the history window.
``cicd_workflow_fact``           one row per CI/CD workflow run.
``platform_sync_state``          watermark and progress of each sync pass.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import BigInteger, Boolean, DateTime, Float, Index, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, SCHEMA_NAME

_TS = DateTime(timezone=True)


class AirflowDag(Base):
    __tablename__ = "airflow_dag"
    __table_args__ = ({"schema": SCHEMA_NAME},)

    dag_id: Mapped[str] = mapped_column(String(250), primary_key=True)
    is_paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    has_import_errors: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    is_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    missing_since: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    missed_listings: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    resync_pending: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    is_e2e: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    # Tagged ``long-running``: runs of this DAG are not held to the fixed run-time limit.
    is_long_running: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())


class AirflowDagRunFact(Base):
    __tablename__ = "airflow_dag_run_fact"
    __table_args__ = (
        Index("ix_control_plane_airflow_dag_run_fact_start_date", "start_date"),
        {"schema": SCHEMA_NAME},
    )

    dag_id: Mapped[str] = mapped_column(String(250), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(250), primary_key=True)
    state: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    start_date: Mapped[datetime] = mapped_column(_TS, nullable=False)
    end_date: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    run_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    # The first terminal state this run was ever observed in (success/failed). Written once and
    # kept across later changes, so a manual "mark success" cannot rewrite the month's history.
    first_terminal_state: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)


class AirflowTaskInstanceFact(Base):
    __tablename__ = "airflow_task_instance_fact"
    __table_args__ = (
        Index("ix_control_plane_airflow_task_instance_fact_start_date", "start_date"),
        {"schema": SCHEMA_NAME},
    )

    dag_id: Mapped[str] = mapped_column(String(250), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(250), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(250), primary_key=True)
    map_index: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    state: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    try_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    start_date: Mapped[datetime] = mapped_column(_TS, nullable=False)
    end_date: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    queued_when: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    duration: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    queue_wait_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    # First terminal state ever observed (success/failed/upstream_failed). Written once; see AirflowDagRunFact.
    first_terminal_state: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)


class CicdWorkflowFact(Base):
    __tablename__ = "cicd_workflow_fact"
    __table_args__ = (
        Index("ix_control_plane_cicd_workflow_fact_started_at", "started_at"),
        {"schema": SCHEMA_NAME},
    )

    uid: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(253), nullable=False)
    template: Mapped[str] = mapped_column(String(253), nullable=False)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    started_at: Mapped[datetime] = mapped_column(_TS, nullable=False)
    finished_at: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    run_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    missing_since: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(_TS, nullable=False)


class PlatformSyncState(Base):
    __tablename__ = "platform_sync_state"
    __table_args__ = ({"schema": SCHEMA_NAME},)

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    watermark: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    pass_started_at: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    pass_lower_bound: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    pass_cursor: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    slice_index: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    slice_started_at: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    loaded_from: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    initial_done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    checked_at: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(_TS, nullable=True)
    observed_total: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)


__all__ = [
    "AirflowDag",
    "AirflowDagRunFact",
    "AirflowTaskInstanceFact",
    "CicdWorkflowFact",
    "PlatformSyncState",
]
