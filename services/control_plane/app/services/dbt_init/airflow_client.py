"""Minimal Airflow REST client for DAG trigger (Phase 2 run hooks)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from app.services import airflow_api

logger = logging.getLogger("control_plane.dbt_init.airflow")


async def trigger_dag_run(dag_id: str, conf: dict[str, Any] | None = None) -> dict[str, Any]:
    """POST /api/v2/dags/{dag_id}/dagRuns."""
    body = {
        "conf": conf or {},
        "logical_date": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    try:
        return await airflow_api.request("POST", f"/dags/{dag_id}/dagRuns", json=body)
    except airflow_api.AirflowNotConfigured as exc:
        raise RuntimeError(str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        logger.warning("Airflow trigger failed %s: %s", exc.response.status_code, exc.response.text[:500])
        raise


async def get_dag_run(dag_id: str, dag_run_id: str) -> dict[str, Any]:
    try:
        return await airflow_api.request("GET", f"/dags/{dag_id}/dagRuns/{dag_run_id}", timeout=15.0)
    except airflow_api.AirflowNotConfigured as exc:
        raise RuntimeError(str(exc)) from exc
