"""Business metrics of the data platform for Prometheus.

A background task refreshes each source every ``REFRESH_SECONDS`` and keeps the
result in memory; a custom collector serves the latest snapshot on a separate
port (``settings.platform_metrics_port``) that is not exposed through the
Service/Ingress. Sources are independent: a failing source keeps its last good
values and reports ``fast2dev_exporter_up{source}=0``.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Iterable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector, CollectorRegistry

logger = logging.getLogger("control_plane.platform_metrics")

REFRESH_SECONDS = 120
RUN_HISTORY_DAYS = 35
TASK_HISTORY_DAYS = 31
BACKFILL_PAUSE_SECONDS = 5

Sample = tuple[str, str, list[str], list[tuple[list[str], float]]]

_snapshot: dict[str, list[Sample]] = {}
_health: dict[str, dict[str, float]] = {}
_hurry: set[str] = set()


class SourceDegraded(Exception):
    """A source that still has samples to publish but must report ``up=0``."""

    def __init__(self, samples: list[Sample], reason: str) -> None:
        super().__init__(reason)
        self.samples = samples
        self.reason = reason


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


PERIODS = (("today", 0), ("yesterday", 1), ("week_ago", 7), ("two_weeks_ago", 14))


def _tz():
    from app.config import settings

    try:
        return ZoneInfo(settings.metrics_timezone or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("metrics: unknown time zone %r, using UTC", settings.metrics_timezone)
        return timezone.utc


def _day(ts: Optional[datetime]) -> str:
    return ts.astimezone(_tz()).strftime("%Y-%m-%d") if ts else "unknown"


def _windows(now: datetime) -> list[tuple[str, datetime, datetime]]:
    """Local midnight to the same time of day, today and N days back."""
    tz = _tz()
    out = []
    for name, days in PERIODS:
        end = now - timedelta(days=days)
        local = end.astimezone(tz)
        start = datetime(local.year, local.month, local.day, tzinfo=tz)
        out.append((name, start, end))
    return out


class _Builder:
    def __init__(self) -> None:
        self.samples: list[Sample] = []

    def gauge(self, name: str, doc: str, labels: list[str], rows: Iterable[tuple[list[str], float]]) -> None:
        self.samples.append((name, doc, labels, list(rows)))


_AIRFLOW_FAMILIES: tuple[tuple[str, str, list[str]], ...] = (
    ("dag_info", "Airflow DAGs known to the scheduler.", ["dag_id", "paused", "import_error"]),
    ("import_errors", "DAG files that fail to import.", []),
    ("dag_runs", f"DAG runs per day and state (last {RUN_HISTORY_DAYS} days).", ["dag_id", "state", "day"]),
    ("dag_run_duration_seconds",
     f"Run time of finished DAG runs per local start day (last {RUN_HISTORY_DAYS} days).", ["dag_id", "day", "stat"]),
    ("dag_period_runs",
     "DAG runs started from local midnight to the same time of day, today and 1, 7, 14 days back.",
     ["dag_id", "state", "period"]),
    ("dag_period_run_seconds",
     "Run time of DAG runs that started and finished inside the period window.", ["dag_id", "period"]),
    ("dag_last_run_state", "State of the latest DAG run.", ["dag_id", "state"]),
    ("dag_last_run_duration_seconds", "Duration of the latest finished DAG run.", ["dag_id"]),
    ("dag_last_success_timestamp_seconds", "End time of the latest successful run.", ["dag_id"]),
    ("task_runs_24h", "Task instances started in the last 24h by state.", ["dag_id", "task_id", "state"]),
    ("task_retried_24h", "Task instances that needed more than one try (last 24h).", ["dag_id", "task_id"]),
    ("task_duration_seconds_24h", "Task duration over the last 24h.", ["dag_id", "task_id", "stat"]),
    ("task_runs_month", "Task instances started this calendar month (UTC) by state.", ["dag_id", "state"]),
    ("task_tries_month", "Task attempts this calendar month, retries included.", ["dag_id"]),
    ("task_daily_duration_seconds",
     f"Run time of finished task instances per local start day (last {TASK_HISTORY_DAYS} days): "
     "sum, max, and count of task instances.",
     ["dag_id", "task_id", "day", "stat"]),
    ("queue_wait_seconds_24h", "Average time tasks waited in the queue (last 24h).", ["dag_id"]),
)


_AIRFLOW_OUTCOME_FAMILIES: tuple[tuple[str, str, list[str]], ...] = (
    ("dag_run_outcomes",
     f"DAG runs by their first terminal outcome (success/failed), per local start day (last {RUN_HISTORY_DAYS} days). "
     "Frozen when a run first finishes, so a later manual mark-success does not change it.",
     ["dag_id", "outcome", "day"]),
    ("task_run_outcomes_month",
     "Task instances started this calendar month by their first terminal outcome. "
     "Frozen when a task first finishes, so a later manual mark-success does not change it.",
     ["dag_id", "outcome"]),
)


_AIRFLOW_RUNNING_FAMILIES: tuple[tuple[str, str, list[str]], ...] = (
    ("dag_run_running_started_timestamp_seconds",
     "Start time of DAG runs that have not finished (E2E DAGs excluded); long_running is true for DAGs "
     "tagged long-running.",
     ["dag_id", "run_id", "long_running"]),
    ("dag_run_duration_p95_seconds",
     "95th percentile run time of the successful runs per DAG (last 30 days, at least 3 runs).", ["dag_id"]),
)


def _airflow_samples(families: dict[str, list[tuple[list[str], float]]]) -> list[Sample]:
    """Gauges for every Airflow family whose data is loaded, in a fixed order."""
    b = _Builder()
    for key, doc, labels in _AIRFLOW_FAMILIES:
        if key in families:
            b.gauge(f"fast2dev_airflow_{key}", doc, labels, families[key])
    return b.samples


def _airflow_outcome_samples(families: dict[str, list[tuple[list[str], float]]]) -> list[Sample]:
    """Gauges for the immutable first-terminal-outcome families, kept apart from the live mirror."""
    b = _Builder()
    for key, doc, labels in _AIRFLOW_OUTCOME_FAMILIES:
        if key in families:
            b.gauge(f"fast2dev_airflow_{key}", doc, labels, families[key])
    return b.samples


def _airflow_running_samples(families: dict[str, list[tuple[list[str], float]]]) -> list[Sample]:
    """Gauges for runs still in progress and the usual run time they are compared with."""
    b = _Builder()
    for key, doc, labels in _AIRFLOW_RUNNING_FAMILIES:
        if key in families:
            b.gauge(f"fast2dev_airflow_{key}", doc, labels, families[key])
    return b.samples


async def _collect_airflow() -> list[Sample]:
    """Sync the stored Airflow facts, then compute every metric from the store.

    A failed or lagging sync still publishes fresh samples and reports the source as down.
    The short refresh pause is asked for only by a sync that returned with history left to load.
    """
    from app.services import airflow_api
    from app.services.metric_facts import airflow_sync, store

    now = datetime.now(timezone.utc)
    reason = None
    try:
        status = await asyncio.wait_for(airflow_sync.sync(now), airflow_sync.SYNC_HARD_CAP_SECONDS)
        if status.backlog:
            _hurry.add("airflow")
        else:
            _hurry.discard("airflow")
    except Exception as exc:  # noqa: BLE001
        _hurry.discard("airflow")
        reason = f"sync failed ({airflow_api.api_base() or 'no API URL'}): {exc!r}"
    data = await store.run(store.airflow_metrics, now, _tz())
    samples = (_airflow_samples(data.families) + _airflow_outcome_samples(data.families)
               + _airflow_running_samples(data.families))
    reason = reason or data.not_ready_reason or data.lag_reason
    if reason:
        raise SourceDegraded(samples, reason)
    return samples


async def _collect_project_runs(project_model, run_model, prefix: str, what: str,
                                extra: Callable[[Any], list[tuple[str, str, float]]], last_ts_attr: str) -> list[Sample]:
    from sqlalchemy import select

    from app.db import SessionLocal

    since = datetime.now(timezone.utc) - timedelta(days=RUN_HISTORY_DAYS)
    async with SessionLocal() as session:
        projects = (await session.execute(select(project_model))).scalars().all()
        runs = (await session.execute(select(run_model).where(run_model.started_at >= since))).scalars().all()
    names = {p.id: p.name for p in projects}
    b = _Builder()
    b.gauge(f"{prefix}_project_info", f"{what} projects.", ["project", "enabled", "scheduled", "last_status"],
            [([p.name, str(bool(p.enabled)).lower(), str(bool(p.schedule_enabled)).lower(), p.last_status or "never"], 1)
             for p in projects])
    per_metric: dict[str, tuple[str, list[tuple[list[str], float]]]] = {}
    for p in projects:
        for metric, doc, value in extra(p):
            per_metric.setdefault(metric, (doc, []))[1].append(([p.name], value))
    for metric, (doc, rows) in per_metric.items():
        b.gauge(f"{prefix}_{metric}", doc, ["project"], rows)
    b.gauge(f"{prefix}_last_run_timestamp_seconds", f"Time of the latest {what} run.", ["project"],
            [([p.name], _parse_ts(getattr(p, last_ts_attr)).timestamp()) for p in projects if getattr(p, last_ts_attr)])
    counts: dict[tuple[str, str, str], int] = defaultdict(int)
    durations: dict[str, list[float]] = defaultdict(list)
    for r in runs:
        name = names.get(r.project_id, str(r.project_id))
        counts[(name, r.status or "unknown", _day(_parse_ts(r.started_at)))] += 1
        if r.finished_at and r.started_at:
            durations[name].append((_parse_ts(r.finished_at) - _parse_ts(r.started_at)).total_seconds())
    b.gauge(f"{prefix}_runs", f"{what} runs per day and status (last {RUN_HISTORY_DAYS} days).", ["project", "status", "day"],
            [([n, s, d], c) for (n, s, d), c in counts.items()])
    b.gauge(f"{prefix}_run_duration_seconds_avg", f"Average {what} run duration (last {RUN_HISTORY_DAYS} days).", ["project"],
            [([n], sum(v) / len(v)) for n, v in durations.items() if v])
    return b.samples


async def _collect_f2dq() -> list[Sample]:
    from app.models.quality import QualityProject, QualityRun

    return await _collect_project_runs(
        QualityProject, QualityRun, "fast2dev_f2dq", "Data quality (f2dq)",
        lambda p: [("alerts", "Open data quality alerts.", p.alert_count or 0),
                   ("schema_drift", "Detected schema changes.", p.schema_drift_count or 0),
                   ("tests", "Data quality tests defined.", p.test_count or 0)],
        "last_run_at")


async def _collect_f2dc() -> list[Sample]:
    from app.models.catalog import CatalogBuild, CatalogProject

    return await _collect_project_runs(
        CatalogProject, CatalogBuild, "fast2dev_f2dc", "Data catalog (f2dc)",
        lambda p: [("models", "dbt models documented in the catalog.", p.model_count or 0),
                   ("columns", "Columns documented in the catalog.", p.column_count or 0),
                   ("site_size_bytes", "Size of the built catalog site.", p.last_built_size_bytes or 0)],
        "last_build_at")


async def _collect_streaming() -> list[Sample]:
    from sqlalchemy import select

    from app.db import SessionLocal
    from app.models.streaming import StreamingPipeline
    from app.services.streaming import seatunnel

    async with SessionLocal() as session:
        pipelines = (await session.execute(select(StreamingPipeline))).scalars().all()
    b = _Builder()
    info, err, scalars, tables = [], [], defaultdict(list), defaultdict(list)
    fields = {"SourceReceivedCount": "rows_received", "SinkWriteCount": "rows_written",
              "SinkCommittedCount": "rows_committed", "SourceReceivedBytes": "bytes_received",
              "SinkWriteBytes": "bytes_written", "SourceReceivedQPS": "rows_received_per_second",
              "SinkWriteQPS": "rows_written_per_second", "IntermediateQueueSize": "queue_size"}
    for p in pipelines:
        status = "not_submitted"
        if p.job_id:
            try:
                job = await seatunnel.job_info(p.job_id)
                status = (job.get("jobStatus") or "not_found").lower()
                metrics = job.get("metrics") or {}
                for src, dst in fields.items():
                    if src in metrics:
                        scalars[dst].append(([p.name], _num(metrics[src])))
                for src, dst in (("TableSourceReceivedCount", "received"), ("TableSinkWriteCount", "written")):
                    for table, value in (metrics.get(src) or {}).items():
                        tables[dst].append(([p.name, table], _num(value)))
            except Exception:  # noqa: BLE001
                status = "unreachable"
        info.append(([p.name, p.source_type, p.sink_type, p.desired_state, status], 1))
        err.append(([p.name], 1 if p.last_error else 0))
    b.gauge("fast2dev_streaming_pipeline_info", "Streaming pipelines with desired and actual job state.",
            ["pipeline", "source", "sink", "desired_state", "job_status"], info)
    b.gauge("fast2dev_streaming_pipeline_has_error", "1 when the pipeline recorded an error.", ["pipeline"], err)
    for name, rows in scalars.items():
        b.gauge(f"fast2dev_streaming_{name}", f"Streaming job metric {name} since job start.", ["pipeline"], rows)
    for name, rows in tables.items():
        b.gauge(f"fast2dev_streaming_table_rows_{name}", f"Rows {name} per table since job start.", ["pipeline", "table"], rows)
    return b.samples


_CICD_FAMILIES: tuple[tuple[str, str, list[str]], ...] = (
    ("runs", f"CI/CD workflow runs per template, phase and day (last {RUN_HISTORY_DAYS} days).",
     ["template", "phase", "day"]),
    ("run_duration_seconds",
     f"Run time of finished CI/CD workflows per template and local start day (last {RUN_HISTORY_DAYS} days).",
     ["template", "day", "stat"]),
    ("period_runs",
     "CI/CD runs started from local midnight to the same time of day, today and 1, 7, 14 days back.",
     ["template", "phase", "period"]),
    ("period_run_seconds", "Run time of CI/CD runs that started and finished inside the period window.",
     ["template", "period"]),
    ("active", "CI/CD workflows running or waiting now.", ["phase"]),
    ("last_run_timestamp_seconds", "Start time of the latest run per template.", ["template", "phase"]),
)


def _cicd_samples(families: dict[str, list[tuple[list[str], float]]]) -> list[Sample]:
    """Gauges for every CI/CD family that has data, in a fixed order."""
    b = _Builder()
    for key, doc, labels in _CICD_FAMILIES:
        if key in families:
            b.gauge(f"fast2dev_cicd_{key}", doc, labels, families[key])
    return b.samples


async def _collect_cicd() -> list[Sample]:
    """Sync the stored CI/CD workflow runs, then compute the run metrics from the store.

    Live Workflow objects give the running and not yet archived runs; the Argo workflow archive
    gives the finished ones the TTL strategy already removed. A failed or lagging sync still
    publishes the stored runs and reports the source as down.
    """
    from app.config import settings
    from app.services.metric_facts import cicd_sync, store

    now = datetime.now(timezone.utc)
    reason = None
    result = None
    try:
        result = await asyncio.wait_for(cicd_sync.sync(now), cicd_sync.SYNC_HARD_CAP_SECONDS)
    except Exception as exc:  # noqa: BLE001
        _hurry.discard("cicd")
        reason = f"sync failed: {exc!r}"
    else:
        if result is None:
            _hurry.discard("cicd")
            return []
        if result.backlog:
            _hurry.add("cicd")
        else:
            _hurry.discard("cicd")
    data = await store.run(store.cicd_metrics, now, _tz(), bool(settings.argo_server_url))
    families = dict(data.families)
    if result is not None:
        families["active"] = result.active
    samples = _cicd_samples(families)
    reason = reason or data.lag_reason or data.not_ready_reason
    if reason:
        raise SourceDegraded(samples, reason)
    return samples


async def _collect_users() -> list[Sample]:
    from sqlalchemy import func, select

    from app.db import SessionLocal
    from app.models.user import User

    now = datetime.now(timezone.utc)
    b = _Builder()
    async with SessionLocal() as session:
        total = (await session.execute(select(func.count()).select_from(User))).scalar_one()
        active = []
        for period, delta in (("5m", timedelta(minutes=5)), ("24h", timedelta(hours=24)), ("7d", timedelta(days=7)), ("30d", timedelta(days=30))):
            n = (await session.execute(select(func.count()).select_from(User).where(User.last_login_at >= now - delta))).scalar_one()
            active.append(([period], n))
    b.gauge("fast2dev_users", "Users known to the control plane.", [], [([], total)])
    b.gauge("fast2dev_users_active", "Users who signed in within the period.", ["period"], active)
    return b.samples


SOURCES: dict[str, Callable[[], Awaitable[list[Sample]]]] = {
    "airflow": _collect_airflow,
    "f2dq": _collect_f2dq,
    "f2dc": _collect_f2dc,
    "streaming": _collect_streaming,
    "users": _collect_users,
    "cicd": _collect_cicd,
}


async def refresh_once() -> None:
    for name, fn in SOURCES.items():
        started = time.monotonic()
        try:
            _snapshot[name] = await asyncio.wait_for(fn(), timeout=90)
            _health[name] = {"up": 1, "last_success": time.time(), "duration": time.monotonic() - started}
        except SourceDegraded as exc:
            _snapshot[name] = exc.samples
            logger.warning("platform metrics source %s degraded: %s", name, exc.reason)
            prev = _health.get(name, {})
            _health[name] = {"up": 0, "last_success": prev.get("last_success", 0), "duration": time.monotonic() - started}
        except Exception as exc:  # noqa: BLE001
            logger.warning("platform metrics source %s failed: %s", name, exc)
            prev = _health.get(name, {})
            _health[name] = {"up": 0, "last_success": prev.get("last_success", 0), "duration": time.monotonic() - started}


async def refresh_forever() -> None:
    while True:
        await refresh_once()
        await asyncio.sleep(BACKFILL_PAUSE_SECONDS if _hurry else REFRESH_SECONDS)


class PlatformCollector(Collector):
    def collect(self):
        for samples in list(_snapshot.values()):
            for name, doc, labels, rows in samples:
                family = GaugeMetricFamily(name, doc, labels=labels)
                for values, value in rows:
                    family.add_metric(values, value)
                yield family
        for metric, key, doc in (("fast2dev_exporter_up", "up", "1 when the last refresh of the source succeeded."),
                                 ("fast2dev_exporter_last_success_timestamp_seconds", "last_success", "Time of the last successful refresh."),
                                 ("fast2dev_exporter_duration_seconds", "duration", "Duration of the last refresh.")):
            family = GaugeMetricFamily(metric, doc, labels=["source"])
            for source, h in _health.items():
                family.add_metric([source], h.get(key, 0))
            yield family


def start(port: int) -> asyncio.Task:
    from prometheus_client import start_http_server

    registry = CollectorRegistry(auto_describe=False)
    registry.register(PlatformCollector())
    start_http_server(port, registry=registry)
    logger.info("platform metrics served on :%s/metrics", port)
    return asyncio.create_task(refresh_forever())
