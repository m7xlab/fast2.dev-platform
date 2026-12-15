from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, TypedDict

from prometheus_client import CollectorRegistry, Gauge

from app import aggregations, queries
from app.config import Settings
from app.db import execute_query, get_connection

logger = logging.getLogger(__name__)

METRICS_LOCK = threading.RLock()

DAILY_METRICS = {
    "total_attempts": "Sync attempts started per connection and day (last 60 days).",
    "succeeded": "Succeeded sync attempts per connection and day (last 60 days).",
    "failed": "Failed sync attempts per connection and day (last 60 days).",
    "cancelled": "Cancelled sync attempts per connection and day (last 60 days).",
    "volume_rows": "Records emitted per connection and day (last 60 days).",
    "records_committed": "Records committed per connection and day (last 60 days).",
    "volume_bytes": "Bytes emitted per connection and day (last 60 days).",
    "duration_seconds": "Average sync attempt duration per connection and day (last 60 days).",
    "duration_total_seconds": "Total sync run time per connection and day (last 60 days).",
    "duration_max_seconds": "Longest sync attempt per connection and day (last 60 days).",
}
DAILY_COLUMNS = {
    "total_attempts": "total_attempts",
    "succeeded": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
    "volume_rows": "volume_rows",
    "records_committed": "records_committed",
    "volume_bytes": "volume_bytes",
    "duration_seconds": "duration_avg_seconds",
    "duration_total_seconds": "duration_total_seconds",
    "duration_max_seconds": "duration_max_seconds",
}

PERIOD_METRICS = {
    "attempts": "Sync attempts started from local midnight to the same time of day, per period.",
    "succeeded": "Sync attempts that succeeded within the window, per period.",
    "failed": "Sync attempts that failed within the window, per period.",
    "volume_rows": "Records emitted by attempts finished within the window, per period.",
    "records_committed": "Records committed by attempts finished within the window, per period.",
    "volume_bytes": "Bytes emitted by attempts finished within the window, per period.",
    "duration_seconds": "Run time of attempts finished within the window, per period.",
}


class CollectionPayload(TypedDict):
    connection_status: list[dict[str, Any]]
    running_jobs: float
    job_counts: dict[str, float]
    last_sync_stats: list[dict[str, Any]]
    attempt_rows_24h: list[dict[str, Any]]
    daily_counts_60d: list[dict[str, Any]]
    period_comparison: list[dict[str, Any]]
    table_daily: list[dict[str, Any]]
    table_last_success: list[dict[str, Any]]
    connection_last_success: list[dict[str, Any]]
    pair_aggregations: list[dict[str, Any]]
    running_job_starts: list[dict[str, Any]]
    job_duration_baseline: list[dict[str, Any]]


@dataclass
class CollectionState:
    last_success_timestamp: float = 0.0
    last_attempt_timestamp: float = 0.0
    last_error: str | None = None
    exporter_up: bool = False
    cache_expires_at: float = 0.0
    last_duration_seconds: float = 0.0
    initialized: bool = False
    labelsets: dict[str, set[tuple[str, ...]]] = field(default_factory=dict)


class MetricsManager:
    """Owns the Prometheus registry and updates metrics from Airbyte PostgreSQL."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.registry = CollectorRegistry(auto_describe=True)
        self.state = CollectionState()
        self.prefix = settings.normalized_metrics_prefix
        self._collect_lock = threading.Lock()
        self._create_metrics()

    def _metric_name(self, suffix: str) -> str:
        return f"{self.prefix}_{suffix}"

    def _create_metrics(self) -> None:
        self.exporter_up = Gauge(
            self._metric_name("exporter_up"),
            "Whether the exporter can query the Airbyte database. 1 means healthy, 0 means unhealthy.",
            registry=self.registry,
        )
        self.exporter_last_success_timestamp = Gauge(
            self._metric_name("exporter_last_success_timestamp_seconds"),
            "Unix timestamp of the last successful collection cycle.",
            registry=self.registry,
        )
        self.exporter_last_collection_duration = Gauge(
            self._metric_name("exporter_last_collection_duration_seconds"),
            "Duration of the last collection cycle in seconds.",
            registry=self.registry,
        )
        self.running_jobs = Gauge(
            self._metric_name("running_jobs"),
            "Number of Airbyte sync jobs currently running or pending.",
            registry=self.registry,
        )
        self.sync_failed_last_1h = Gauge(
            self._metric_name("sync_failed_last_1h"),
            "Number of failed sync jobs in the last hour.",
            registry=self.registry,
        )
        self.sync_failed_last_24h = Gauge(
            self._metric_name("sync_failed_last_24h"),
            "Number of failed sync jobs in the last 24 hours.",
            registry=self.registry,
        )
        self.sync_succeeded_last_24h = Gauge(
            self._metric_name("sync_succeeded_last_24h"),
            "Number of succeeded sync jobs in the last 24 hours.",
            registry=self.registry,
        )
        self.sync_cancelled_last_24h = Gauge(
            self._metric_name("sync_cancelled_last_24h"),
            "Number of cancelled sync jobs in the last 24 hours.",
            registry=self.registry,
        )

        self.connection_info = Gauge(
            self._metric_name("connection_info"),
            "Airbyte connection metadata. Value is always 1.",
            ["connection_id", "connection_name", "source_name", "destination_name"],
            registry=self.registry,
        )
        self.connection_status = Gauge(
            self._metric_name("connection_status"),
            "Airbyte connection status as a labeled gauge. Value is always 1 for the current status label.",
            ["connection_id", "connection_name", "status"],
            registry=self.registry,
        )
        self.sync_last_duration_seconds = Gauge(
            self._metric_name("sync_last_duration_seconds"),
            "Duration in seconds for the latest known sync attempt per connection.",
            ["connection_id", "connection_name"],
            registry=self.registry,
        )
        self.sync_records_committed = Gauge(
            self._metric_name("sync_records_committed"),
            "Records committed by the latest known sync attempt per connection.",
            ["connection_id", "connection_name"],
            registry=self.registry,
        )
        self.sync_records_emitted = Gauge(
            self._metric_name("sync_records_emitted"),
            "Records emitted by the latest known sync attempt per connection.",
            ["connection_id", "connection_name"],
            registry=self.registry,
        )
        self.sync_bytes_committed = Gauge(
            self._metric_name("sync_bytes_committed"),
            "Bytes committed by the latest known sync attempt per connection.",
            ["connection_id", "connection_name"],
            registry=self.registry,
        )
        self.sync_bytes_emitted = Gauge(
            self._metric_name("sync_bytes_emitted"),
            "Bytes emitted by the latest known sync attempt per connection.",
            ["connection_id", "connection_name"],
            registry=self.registry,
        )

        # ---- fast2.dev per-attempt gauges (24h window) ------------------------
        self.attempt_info = Gauge(
            self._metric_name("attempt_info"),
            "Airbyte sync attempt metadata. Value is always 1.",
            [
                "connection_id",
                "connection_name",
                "source_connector_name",
                "destination_connector_name",
                "source2destination_name",
                "schedule_time_unit",
                "schedule_units",
                "job_id",
                "attempt_id",
                "attempt_status",
            ],
            registry=self.registry,
        )
        self.attempt_volume_rows = Gauge(
            self._metric_name("attempt_volume_rows"),
            "Records emitted by a sync attempt.",
            ["connection_id", "connection_name", "job_id", "attempt_id"],
            registry=self.registry,
        )
        self.attempt_volume_bytes = Gauge(
            self._metric_name("attempt_volume_bytes"),
            "Bytes emitted by a sync attempt.",
            ["connection_id", "connection_name", "job_id", "attempt_id"],
            registry=self.registry,
        )
        self.attempt_duration_seconds = Gauge(
            self._metric_name("attempt_duration_seconds"),
            "Duration in seconds of a sync attempt.",
            ["connection_id", "connection_name", "job_id", "attempt_id"],
            registry=self.registry,
        )
        self.attempt_succeeded = Gauge(
            self._metric_name("attempt_succeeded"),
            "1 if the sync attempt succeeded, 0 otherwise.",
            ["connection_id", "connection_name", "job_id", "attempt_id"],
            registry=self.registry,
        )
        self.attempt_succeeded_first = Gauge(
            self._metric_name("attempt_succeeded_first"),
            "1 if the first sync attempt for a job succeeded, 0 otherwise.",
            ["connection_id", "connection_name", "job_id", "attempt_id"],
            registry=self.registry,
        )
        self.attempt_failed = Gauge(
            self._metric_name("attempt_failed"),
            "1 if the sync attempt failed, 0 otherwise.",
            ["connection_id", "connection_name", "job_id", "attempt_id"],
            registry=self.registry,
        )
        self.attempt_running = Gauge(
            self._metric_name("attempt_running"),
            "1 if the sync attempt is currently running, 0 otherwise.",
            ["connection_id", "connection_name", "job_id", "attempt_id"],
            registry=self.registry,
        )
        self.attempt_failure_type = Gauge(
            self._metric_name("attempt_failure_type"),
            "1 for each (connection_id, failure_type) combination seen in 24h.",
            ["connection_id", "connection_name", "failure_type"],
            registry=self.registry,
        )

        # ---- jobs still running, and the usual run time to compare with -------
        self.job_running_started = Gauge(
            self._metric_name("job_running_started_timestamp_seconds"),
            "Unix timestamp when an unfinished connection job (running, pending or retrying) was created.",
            ["connection_id", "connection_name", "job_id", "config_type", "long_running"],
            registry=self.registry,
        )
        self.job_duration_p95 = Gauge(
            self._metric_name("job_duration_p95_seconds"),
            "95th percentile run time of succeeded jobs per connection and job type (last 30 days, at least 3 jobs).",
            ["connection_id", "connection_name", "config_type"],
            registry=self.registry,
        )

        # ---- fast2.dev per-day counters (60d window) --------------------------
        daily_labels = [
            "connection_id",
            "connection_name",
            "source_connector_name",
            "destination_connector_name",
            "day",
        ]
        self.daily_gauges: dict[str, Gauge] = {}
        for key, doc in DAILY_METRICS.items():
            self.daily_gauges[key] = Gauge(self._metric_name(f"daily_{key}"), doc, daily_labels, registry=self.registry)

        # ---- fast2.dev same-time-of-day comparison windows ---------------------
        period_labels = [
            "connection_id",
            "connection_name",
            "source_connector_name",
            "destination_connector_name",
            "period",
        ]
        self.period_gauges: dict[str, Gauge] = {}
        for key, doc in PERIOD_METRICS.items():
            self.period_gauges[key] = Gauge(self._metric_name(f"period_{key}"), doc, period_labels, registry=self.registry)

        # ---- fast2.dev per-table volume and freshness --------------------------
        table_labels = ["connection_id", "connection_name", "stream_namespace", "stream"]
        self.table_daily_records = Gauge(
            self._metric_name("table_daily_records_committed"),
            "Records committed per table and day (days with a sync only).",
            [*table_labels, "day"],
            registry=self.registry,
        )
        self.table_daily_bytes = Gauge(
            self._metric_name("table_daily_bytes_committed"),
            "Bytes committed per table and day (days with a sync only).",
            [*table_labels, "day"],
            registry=self.registry,
        )
        self.table_last_success = Gauge(
            self._metric_name("table_last_success_timestamp_seconds"),
            "End time of the latest succeeded sync that included the table (last 90 days).",
            table_labels,
            registry=self.registry,
        )
        self.table_last_records = Gauge(
            self._metric_name("table_last_records_committed"),
            "Records committed for the table by its latest succeeded sync.",
            table_labels,
            registry=self.registry,
        )
        self.connection_last_success = Gauge(
            self._metric_name("connection_last_success_timestamp_seconds"),
            "End time of the latest succeeded sync of the connection.",
            ["connection_id", "connection_name"],
            registry=self.registry,
        )

        # ---- fast2.dev per-pair aggregations (pandas, 24h window) ------------
        self.pair_total_attempts = Gauge(
            self._metric_name("pair_total_attempts"),
            "Total sync attempts per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )
        self.pair_success_rate = Gauge(
            self._metric_name("pair_success_rate"),
            "Succeeded attempts / total attempts per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )
        self.pair_success_rate_first = Gauge(
            self._metric_name("pair_success_rate_first"),
            "First-attempt success rate per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )
        self.pair_volume_rows = Gauge(
            self._metric_name("pair_volume_rows"),
            "Total records emitted per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )
        self.pair_volume_bytes = Gauge(
            self._metric_name("pair_volume_bytes"),
            "Total bytes emitted per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )
        self.pair_duration_p50 = Gauge(
            self._metric_name("pair_duration_p50_seconds"),
            "Median attempt duration per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )
        self.pair_duration_p95 = Gauge(
            self._metric_name("pair_duration_p95_seconds"),
            "95th percentile attempt duration per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )
        self.pair_duration_p99 = Gauge(
            self._metric_name("pair_duration_p99_seconds"),
            "99th percentile attempt duration per source->destination pair in the last 24h.",
            ["source_connector_name", "destination_connector_name"],
            registry=self.registry,
        )

    def _remember_labelset(self, metric_key: str, values: tuple[str, ...]) -> None:
        self.state.labelsets.setdefault(metric_key, set()).add(values)

    def _clear_metric(self, metric_key: str, gauge: Gauge) -> None:
        for labels in self.state.labelsets.get(metric_key, set()):
            try:
                gauge.remove(*labels)
            except KeyError:
                pass
        self.state.labelsets[metric_key] = set()

    @staticmethod
    def _label(value: Any) -> str:
        if value is None:
            return "unknown"

        return str(value)[:200]

    @staticmethod
    def _number(value: Any, default: float = 0.0) -> float:
        try:
            if value is None:
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    def should_use_cache(self) -> bool:
        return self.settings.scrape_cache_ttl_seconds > 0 and time.time() < self.state.cache_expires_at

    def collect_if_needed(self) -> None:
        if self.should_use_cache():
            return

        blocking = not self.state.initialized
        if not self._collect_lock.acquire(blocking=blocking):
            logger.debug("collection already in progress; serving cached/stale metrics")
            return

        try:
            if self.should_use_cache():
                return
            self._collect_and_apply()
        finally:
            self._collect_lock.release()

    def _collect_and_apply(self) -> None:
        start = time.monotonic()
        self.state.last_attempt_timestamp = time.time()
        try:
            payload = self._collect_payload_from_db()
            duration = time.monotonic() - start
            now = time.time()
            with METRICS_LOCK:
                self._apply_payload_locked(payload)
                self.exporter_up.set(1)
                self.exporter_last_success_timestamp.set(now)
                self.exporter_last_collection_duration.set(duration)
                self.state.last_success_timestamp = now
                self.state.last_duration_seconds = duration
                self.state.last_error = None
                self.state.exporter_up = True
                self.state.initialized = True
                self.state.cache_expires_at = now + self.settings.scrape_cache_ttl_seconds
            logger.debug("collection succeeded duration=%.3fs", duration)
        except Exception as exc:  
            duration = time.monotonic() - start
            with METRICS_LOCK:
                self.exporter_up.set(0)
                self.exporter_last_collection_duration.set(duration)
                self.state.last_duration_seconds = duration
                self.state.last_error = exc.__class__.__name__
                self.state.exporter_up = False
                self.state.initialized = True
                self.state.cache_expires_at = time.time() + min(self.settings.scrape_cache_ttl_seconds, 10)
            logger.warning("collection failed exception=%s duration=%.3fs", exc, duration)

    def _collect_payload_from_db(self) -> CollectionPayload:
        with get_connection(self.settings) as conn:
            connection_rows = execute_query(conn, queries.CONNECTION_STATUS)
            running_rows = execute_query(conn, queries.RUNNING_JOBS)
            count_rows = execute_query(conn, queries.JOB_COUNTS_24H)
            stats_rows = execute_query(conn, queries.SYNC_LAST_STATS)
            attempt_rows = execute_query(conn, queries.CORE_AIRBYTE_SYNC_STATUS_24H)
            tz = {"tz": self.settings.metrics_timezone}
            daily_rows = execute_query(conn, queries.DAILY_ATTEMPT_COUNTS_60D, tz)
            period_rows = execute_query(conn, queries.PERIOD_COMPARISON, tz)
            table_daily_rows = execute_query(
                conn, queries.TABLE_DAILY, {**tz, "days": self.settings.table_history_days}
            )
            table_last_rows = execute_query(conn, queries.TABLE_LAST_SUCCESS)
            connection_last_rows = execute_query(conn, queries.CONNECTION_LAST_SUCCESS)
            running_start_rows = execute_query(conn, queries.RUNNING_JOB_STARTS)
            baseline_rows = execute_query(conn, queries.JOB_DURATION_BASELINE)

        running_jobs = self._number(running_rows[0].get("running_jobs", 0) if running_rows else 0)
        counts = count_rows[0] if count_rows else {}
        try:
            pair_rows = aggregations.compute_pair_aggregations(attempt_rows)
        except Exception as exc:
            logger.warning("pandas aggregation failed exception=%s", exc.__class__.__name__)
            pair_rows = []
        return {
            "connection_status": connection_rows,
            "running_jobs": running_jobs,
            "job_counts": {
                "failed_last_1h": self._number(counts.get("failed_last_1h")),
                "failed_last_24h": self._number(counts.get("failed_last_24h")),
                "succeeded_last_24h": self._number(counts.get("succeeded_last_24h")),
                "cancelled_last_24h": self._number(counts.get("cancelled_last_24h")),
            },
            "last_sync_stats": stats_rows,
            "attempt_rows_24h": attempt_rows,
            "daily_counts_60d": daily_rows,
            "period_comparison": period_rows,
            "table_daily": table_daily_rows,
            "table_last_success": table_last_rows,
            "connection_last_success": connection_last_rows,
            "pair_aggregations": pair_rows,
            "running_job_starts": running_start_rows,
            "job_duration_baseline": baseline_rows,
        }

    def _apply_payload_locked(self, payload: CollectionPayload) -> None:
        """Apply a fully collected payload. Caller must hold METRICS_LOCK."""
        self._apply_connection_status(payload["connection_status"])
        self.running_jobs.set(payload["running_jobs"])
        counts = payload["job_counts"]
        self.sync_failed_last_1h.set(counts["failed_last_1h"])
        self.sync_failed_last_24h.set(counts["failed_last_24h"])
        self.sync_succeeded_last_24h.set(counts["succeeded_last_24h"])
        self.sync_cancelled_last_24h.set(counts["cancelled_last_24h"])
        self._apply_last_sync_stats(payload["last_sync_stats"])
        self._apply_attempt_rows_24h(payload["attempt_rows_24h"])
        self._apply_daily_counts_60d(payload["daily_counts_60d"])
        self._apply_period_comparison(payload["period_comparison"])
        self._apply_tables(payload.get("table_daily", []), payload.get("table_last_success", []))
        self._apply_connection_last_success(payload.get("connection_last_success", []))
        self._apply_pair_aggregations(payload["pair_aggregations"])
        self._apply_running_jobs(payload.get("running_job_starts", []), payload.get("job_duration_baseline", []))

    def _apply_connection_status(self, rows: list[dict[str, Any]]) -> None:
        self._clear_metric("connection_info", self.connection_info)
        self._clear_metric("connection_status", self.connection_status)
        for row in rows:
            info_labels = (
                self._label(row.get("connection_id")),
                self._label(row.get("connection_name")),
                self._label(row.get("source_name")),
                self._label(row.get("destination_name")),
            )
            status_labels = (
                self._label(row.get("connection_id")),
                self._label(row.get("connection_name")),
                self._label(row.get("status")),
            )
            self.connection_info.labels(*info_labels).set(1)
            self.connection_status.labels(*status_labels).set(1)
            self._remember_labelset("connection_info", info_labels)
            self._remember_labelset("connection_status", status_labels)

    def _apply_last_sync_stats(self, rows: list[dict[str, Any]]) -> None:
        metric_map = {
            "sync_last_duration_seconds": self.sync_last_duration_seconds,
            "sync_records_committed": self.sync_records_committed,
            "sync_records_emitted": self.sync_records_emitted,
            "sync_bytes_committed": self.sync_bytes_committed,
            "sync_bytes_emitted": self.sync_bytes_emitted,
        }
        for metric_key, gauge in metric_map.items():
            self._clear_metric(metric_key, gauge)

        for row in rows:
            labels = (self._label(row.get("connection_id")), self._label(row.get("connection_name")))
            values = {
                "sync_last_duration_seconds": row.get("duration_seconds"),
                "sync_records_committed": row.get("records_committed"),
                "sync_records_emitted": row.get("records_emitted"),
                "sync_bytes_committed": row.get("bytes_committed"),
                "sync_bytes_emitted": row.get("bytes_emitted"),
            }
            for metric_key, gauge in metric_map.items():
                gauge.labels(*labels).set(self._number(values[metric_key]))
                self._remember_labelset(metric_key, labels)

    def _apply_attempt_rows_24h(self, rows: list[dict[str, Any]]) -> None:
        """Apply per-attempt fact rows (last 24h) to gauges."""
        info_gauge_metrics = {
            "attempt_info": self.attempt_info,
            "attempt_volume_rows": self.attempt_volume_rows,
            "attempt_volume_bytes": self.attempt_volume_bytes,
            "attempt_duration_seconds": self.attempt_duration_seconds,
            "attempt_succeeded": self.attempt_succeeded,
            "attempt_succeeded_first": self.attempt_succeeded_first,
            "attempt_failed": self.attempt_failed,
            "attempt_running": self.attempt_running,
            "attempt_failure_type": self.attempt_failure_type,
        }
        for metric_key in (
            "attempt_info",
            "attempt_volume_rows",
            "attempt_volume_bytes",
            "attempt_duration_seconds",
            "attempt_succeeded",
            "attempt_succeeded_first",
            "attempt_failed",
            "attempt_running",
            "attempt_failure_type",
        ):
            self._clear_metric(metric_key, info_gauge_metrics[metric_key])

        for row in rows:
            connection_id = self._label(row.get("connection_id"))
            attempt_id_label = self._label(row.get("attempt_id"))
            job_id_label = self._label(row.get("job_id"))
            info_labels = (
                connection_id,
                self._label(row.get("connection_name")),
                self._label(row.get("source_connector_name")),
                self._label(row.get("destination_connector_name")),
                self._label(row.get("source2destination_name")),
                self._label(row.get("schedule_time_unit")),
                self._label(row.get("schedule_units")),
                job_id_label,
                attempt_id_label,
                self._label(row.get("attempt_status")),
            )
            self.attempt_info.labels(*info_labels).set(1)
            self._remember_labelset("attempt_info", info_labels)

            connection_name = self._label(row.get("connection_name"))
            attempt_labels = (connection_id, connection_name, job_id_label, attempt_id_label)
            self.attempt_volume_rows.labels(*attempt_labels).set(self._number(row.get("volume_rows")))
            self._remember_labelset("attempt_volume_rows", attempt_labels)
            self.attempt_volume_bytes.labels(*attempt_labels).set(self._number(row.get("volume_bytes")))
            self._remember_labelset("attempt_volume_bytes", attempt_labels)
            self.attempt_duration_seconds.labels(*attempt_labels).set(self._number(row.get("attempt_duration")))
            self._remember_labelset("attempt_duration_seconds", attempt_labels)
            self.attempt_succeeded.labels(*attempt_labels).set(self._number(row.get("attempt_succeeded")))
            self._remember_labelset("attempt_succeeded", attempt_labels)
            self.attempt_succeeded_first.labels(*attempt_labels).set(self._number(row.get("attempt_succeeded_first")))
            self._remember_labelset("attempt_succeeded_first", attempt_labels)
            self.attempt_failed.labels(*attempt_labels).set(self._number(row.get("attempt_failed")))
            self._remember_labelset("attempt_failed", attempt_labels)
            self.attempt_running.labels(*attempt_labels).set(self._number(row.get("attempt_running")))
            self._remember_labelset("attempt_running", attempt_labels)

            failure_labels = (connection_id, connection_name, self._label(row.get("failure_type")))
            self.attempt_failure_type.labels(*failure_labels).set(1)
            self._remember_labelset("attempt_failure_type", failure_labels)

    def _apply_daily_counts_60d(self, rows: list[dict[str, Any]]) -> None:
        """Apply per-day counters (last 60 days) to gauges."""
        for key, gauge in self.daily_gauges.items():
            self._clear_metric(f"daily_{key}", gauge)

        for row in rows:
            day_value = row.get("day")
            day_label = day_value.strftime("%Y-%m-%d") if hasattr(day_value, "strftime") else self._label(day_value)
            labels = (
                self._label(row.get("connection_id")),
                self._label(row.get("connection_name")),
                self._label(row.get("source_connector_name")),
                self._label(row.get("destination_connector_name")),
                day_label,
            )
            for key, gauge in self.daily_gauges.items():
                gauge.labels(*labels).set(self._number(row.get(DAILY_COLUMNS[key])))
                self._remember_labelset(f"daily_{key}", labels)

    def _apply_period_comparison(self, rows: list[dict[str, Any]]) -> None:
        """Apply today / yesterday / week_ago / two_weeks_ago windows, all up to the same time of day."""
        for key, gauge in self.period_gauges.items():
            self._clear_metric(f"period_{key}", gauge)

        for row in rows:
            labels = (
                self._label(row.get("connection_id")),
                self._label(row.get("connection_name")),
                self._label(row.get("source_connector_name")),
                self._label(row.get("destination_connector_name")),
                self._label(row.get("period")),
            )
            for key, gauge in self.period_gauges.items():
                gauge.labels(*labels).set(self._number(row.get(key)))
                self._remember_labelset(f"period_{key}", labels)

    def _table_labels(self, row: dict[str, Any]) -> tuple[str, ...]:
        return (
            self._label(row.get("connection_id")),
            self._label(row.get("connection_name")),
            self._label(row.get("stream_namespace")),
            self._label(row.get("stream")),
        )

    def _apply_tables(self, daily: list[dict[str, Any]], last: list[dict[str, Any]]) -> None:
        """Per-table records and bytes per day, and when each table was last loaded."""
        gauges = {
            "table_daily_records": self.table_daily_records,
            "table_daily_bytes": self.table_daily_bytes,
            "table_last_success": self.table_last_success,
            "table_last_records": self.table_last_records,
        }
        for key, gauge in gauges.items():
            self._clear_metric(key, gauge)

        for row in daily:
            labels = (*self._table_labels(row), self._label(row.get("day")))
            self.table_daily_records.labels(*labels).set(self._number(row.get("records_committed")))
            self.table_daily_bytes.labels(*labels).set(self._number(row.get("bytes_committed")))
            self._remember_labelset("table_daily_records", labels)
            self._remember_labelset("table_daily_bytes", labels)

        for row in last:
            labels = self._table_labels(row)
            self.table_last_success.labels(*labels).set(self._number(row.get("last_success_timestamp")))
            self.table_last_records.labels(*labels).set(self._number(row.get("records_committed")))
            self._remember_labelset("table_last_success", labels)
            self._remember_labelset("table_last_records", labels)

    def _apply_connection_last_success(self, rows: list[dict[str, Any]]) -> None:
        self._clear_metric("connection_last_success", self.connection_last_success)
        for row in rows:
            labels = (self._label(row.get("connection_id")), self._label(row.get("connection_name")))
            self.connection_last_success.labels(*labels).set(self._number(row.get("last_success_timestamp")))
            self._remember_labelset("connection_last_success", labels)

    def _apply_running_jobs(self, running: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> None:
        """Start time of every unfinished job, and the usual run time per connection and job type."""
        self._clear_metric("job_running_started", self.job_running_started)
        self._clear_metric("job_duration_p95", self.job_duration_p95)
        for row in running:
            labels = (
                self._label(row.get("connection_id")),
                self._label(row.get("connection_name")),
                self._label(row.get("job_id")),
                self._label(row.get("config_type")),
                "true" if row.get("long_running") else "false",
            )
            self.job_running_started.labels(*labels).set(self._number(row.get("started_timestamp")))
            self._remember_labelset("job_running_started", labels)
        for row in baseline:
            labels = (
                self._label(row.get("connection_id")),
                self._label(row.get("connection_name")),
                self._label(row.get("config_type")),
            )
            self.job_duration_p95.labels(*labels).set(self._number(row.get("p95_seconds")))
            self._remember_labelset("job_duration_p95", labels)

    def _apply_pair_aggregations(self, rows: list[dict[str, Any]]) -> None:
        """Apply pandas pre-aggregations (per source->destination pair)."""
        metric_keys = (
            "pair_total_attempts",
            "pair_success_rate",
            "pair_success_rate_first",
            "pair_volume_rows",
            "pair_volume_bytes",
            "pair_duration_p50",
            "pair_duration_p95",
            "pair_duration_p99",
        )
        metric_gauge_map = {
            "pair_total_attempts": self.pair_total_attempts,
            "pair_success_rate": self.pair_success_rate,
            "pair_success_rate_first": self.pair_success_rate_first,
            "pair_volume_rows": self.pair_volume_rows,
            "pair_volume_bytes": self.pair_volume_bytes,
            "pair_duration_p50": self.pair_duration_p50,
            "pair_duration_p95": self.pair_duration_p95,
            "pair_duration_p99": self.pair_duration_p99,
        }
        for metric_key in metric_keys:
            self._clear_metric(metric_key, metric_gauge_map[metric_key])

        for row in rows:
            labels = (
                self._label(row.get("source_connector_name")),
                self._label(row.get("destination_connector_name")),
            )
            metric_gauge_map["pair_total_attempts"].labels(*labels).set(self._number(row.get("total_attempts")))
            metric_gauge_map["pair_success_rate"].labels(*labels).set(self._number(row.get("success_rate")))
            metric_gauge_map["pair_success_rate_first"].labels(*labels).set(self._number(row.get("success_rate_first")))
            metric_gauge_map["pair_volume_rows"].labels(*labels).set(self._number(row.get("volume_rows")))
            metric_gauge_map["pair_volume_bytes"].labels(*labels).set(self._number(row.get("volume_bytes")))
            metric_gauge_map["pair_duration_p50"].labels(*labels).set(self._number(row.get("duration_p50")))
            metric_gauge_map["pair_duration_p95"].labels(*labels).set(self._number(row.get("duration_p95")))
            metric_gauge_map["pair_duration_p99"].labels(*labels).set(self._number(row.get("duration_p99")))
            for metric_key in metric_keys:
                self._remember_labelset(metric_key, labels)
