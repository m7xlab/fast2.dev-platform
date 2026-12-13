"""MotherDuck statistics served by ``/api/stats/motherduck``.

Storage comes from ``MD_INFORMATION_SCHEMA.STORAGE_INFO`` (refreshed every 1-6
hours) and ``STORAGE_INFO_HISTORY`` (one row per database and day, 30 days).
Query activity comes from ``QUERY_HISTORY``, which MotherDuck only offers on the
Business plan; on other plans that part reports itself unavailable. dbt run
times come from the Airflow task facts the control plane already stores, so
they need no warehouse query.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger("control_plane.stats.motherduck")

DEFAULT_DAYS = 30
MAX_DAYS = 90
_PLAN_ERROR = "not available on your plan"
_DBT_TASK_PREFIXES = ("models.", "seeds.", "snapshots.")


DUCKDB_HOME = os.getenv("DUCKDB_HOME_DIR") or "/tmp/duckdb-home"


class MotherduckNotConfigured(RuntimeError):
    pass


class QueryHistoryUnavailable(RuntimeError):
    pass


def _token() -> str:
    token = os.environ.get("MOTHERDUCK_TOKEN", "").strip()
    if token:
        return token
    secrets_dir = os.getenv("MOTHERDUCK_SECRETS_DIR") or "/fast2dev/secrets/motherduck"
    try:
        return (Path(secrets_dir) / "MOTHERDUCK_TOKEN").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def connect(database: str):
    """Open MotherDuck with the mounted token and a writable DuckDB home (the pod's HOME is read-only)."""
    token = _token()
    if not token:
        raise MotherduckNotConfigured("no MotherDuck token mounted")
    import duckdb

    Path(DUCKDB_HOME, "extensions").mkdir(parents=True, exist_ok=True)
    return duckdb.connect(
        f"md:{database}",
        config={
            "motherduck_token": token,
            "home_directory": DUCKDB_HOME,
            "extension_directory": f"{DUCKDB_HOME}/extensions",
        },
    )


def motherduck_stats_available() -> bool:
    return settings.platform_dwh == "motherduck"


def clamp_days(days: int | None) -> int:
    if days is None:
        return DEFAULT_DAYS
    return max(1, min(int(days), MAX_DAYS))


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _query_sync(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    con = connect("")
    try:
        cur = con.execute(sql, params or [])
        names = [d[0] for d in cur.description]
        return [{n: _plain(v) for n, v in zip(names, row)} for row in cur.fetchall()]
    finally:
        con.close()


async def run_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    try:
        return await asyncio.to_thread(_query_sync, sql, params)
    except MotherduckNotConfigured:
        raise
    except Exception as exc:  # noqa: BLE001
        if _PLAN_ERROR in str(exc).lower():
            raise QueryHistoryUnavailable(str(exc)) from exc
        raise


# Storage ------------------------------------------------------------------

STORAGE_SQL = """
    SELECT database_name, user_name, created_ts,
           active_bytes, historical_bytes, retained_for_clone_bytes, failsafe_bytes,
           active_bytes + historical_bytes + retained_for_clone_bytes + failsafe_bytes AS total_bytes,
           transient, computed_ts
    FROM md_information_schema.storage_info
    WHERE deleted_ts IS NULL
    ORDER BY total_bytes DESC, database_name
"""

STORAGE_TREND_SQL = """
    SELECT CAST(computed_ts AS DATE) AS day, database_name,
           max(active_bytes) AS active_bytes,
           max(active_bytes + historical_bytes + retained_for_clone_bytes + failsafe_bytes) AS total_bytes
    FROM md_information_schema.storage_info_history
    WHERE computed_ts >= current_date - CAST(? AS INTEGER)
      AND deleted_ts IS NULL
    GROUP BY 1, 2
    ORDER BY 1, 2
"""


# Query history (Business plan) ---------------------------------------------

# ``LIMIT 0`` is answered without the plan check; reading one row triggers it.
QUERIES_PROBE_SQL = "SELECT query_id FROM md_information_schema.query_history LIMIT 1"

QUERIES_DAILY_SQL = """
    SELECT CAST(start_time AS DATE) AS day,
           count(*) AS queries,
           count(error_message) AS failed,
           sum(epoch(execution_time)) AS execution_seconds,
           sum(epoch(wait_time)) AS wait_seconds
    FROM md_information_schema.query_history
    WHERE start_time >= current_date - CAST(? AS INTEGER)
    GROUP BY 1
    ORDER BY 1
"""

QUERIES_USERS_SQL = """
    SELECT user_name,
           count(*) AS queries,
           count(error_message) AS failed,
           sum(epoch(execution_time)) AS execution_seconds,
           sum(epoch(wait_time)) AS wait_seconds,
           max(start_time) AS last_query
    FROM md_information_schema.query_history
    WHERE start_time >= current_date - CAST(? AS INTEGER)
    GROUP BY 1
    ORDER BY execution_seconds DESC NULLS LAST
    LIMIT 100
"""

QUERIES_SLOWEST_SQL = """
    SELECT start_time, user_name, query_type, instance_type,
           epoch(total_elapsed_time) AS elapsed_seconds,
           epoch(wait_time) AS wait_seconds,
           error_type,
           left(query_text, 300) AS query_text
    FROM md_information_schema.query_history
    WHERE start_time >= current_date - CAST(? AS INTEGER)
    ORDER BY total_elapsed_time DESC NULLS LAST
    LIMIT 50
"""


async def query_history_available() -> bool:
    try:
        await run_query(QUERIES_PROBE_SQL)
        return True
    except QueryHistoryUnavailable:
        return False


# dbt run times (Airflow task facts) ----------------------------------------

_manifest_cache: dict[Path, tuple[float, dict[str, str]]] = {}


def _manifest_types(path: Path) -> dict[str, str]:
    """``node name -> resource_type`` from one project's ``dbt_manifest.json``."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    hit = _manifest_cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    import json

    try:
        nodes = json.loads(path.read_text(encoding="utf-8")).get("nodes") or {}
    except (OSError, ValueError):
        return {}
    types = {
        str(n.get("name")): str(n.get("resource_type"))
        for n in nodes.values()
        if isinstance(n, dict) and n.get("name") and n.get("resource_type")
    }
    _manifest_cache[path] = (mtime, types)
    return types


def node_types() -> dict[str, str]:
    """Resource type of every dbt node known from the projects' manifests.

    Airflow task ids put tests under ``models.<path>`` too, so the prefix alone
    cannot tell a model from its tests.
    """
    from app.services.quality.registry import REPORTS_ROOT

    out: dict[str, str] = {}
    for path in sorted(Path(REPORTS_ROOT).glob("*/dbt_manifest.json")):
        out.update(_manifest_types(path))
    return out


def _dbt_rows(session: Any, since: datetime, types: dict[str, str]) -> list[dict[str, Any]]:
    from sqlalchemy import case, func, or_, select

    from app.models.metric_facts import AirflowDag, AirflowTaskInstanceFact as T

    failed = case((T.first_terminal_state == "failed", 1), else_=0)
    stmt = (
        select(
            T.dag_id,
            T.task_id,
            func.count().label("runs"),
            func.sum(failed).label("failed"),
            func.avg(T.duration).label("avg_seconds"),
            func.max(T.duration).label("max_seconds"),
            func.max(T.start_date).label("last_run"),
        )
        .join(AirflowDag, AirflowDag.dag_id == T.dag_id, isouter=True)
        .where(T.start_date >= since)
        .where(or_(*[T.task_id.startswith(p) for p in _DBT_TASK_PREFIXES]))
        .where(or_(AirflowDag.is_e2e.is_(None), AirflowDag.is_e2e.is_(False)))
        .group_by(T.dag_id, T.task_id)
        .order_by(func.avg(T.duration).desc().nulls_last())
    )
    out = []
    for row in session.execute(stmt).all():
        parts = row.task_id.split(".")
        out.append({
            "dag_id": row.dag_id,
            "task_id": row.task_id,
            "node": parts[-1],
            "resource_type": types.get(parts[-1]) or parts[0].rstrip("s"),
            "runs": int(row.runs or 0),
            "failed": int(row.failed or 0),
            "avg_seconds": _plain(row.avg_seconds),
            "max_seconds": _plain(row.max_seconds),
            "last_run": _plain(row.last_run),
        })
    return out


async def dbt_runs(days: int) -> list[dict[str, Any]]:
    from app.services.metric_facts import store

    since = datetime.now(timezone.utc) - timedelta(days=days)
    types = await asyncio.to_thread(node_types)
    return await store.run(_dbt_rows, since, types)
