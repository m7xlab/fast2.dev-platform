"""Every per-connection series carries the connection name, and day/period windows land in their gauges."""
import pytest

from app.config import Settings
from app.metrics import MetricsManager

CONNECTION = {"connection_id": "c-1", "connection_name": "Asana → BigQuery",
              "source_connector_name": "Asana", "destination_connector_name": "BigQuery"}


@pytest.fixture()
def manager(monkeypatch):
    for key, value in {"AIRBYTE_DB_HOST": "db", "AIRBYTE_DB_NAME": "airbyte", "AIRBYTE_DB_USER": "u",
                       "AIRBYTE_DB_PASSWORD": "p", "METRICS_TIMEZONE": "Europe/Vilnius"}.items():
        monkeypatch.setenv(key, value)
    return MetricsManager(Settings())


def _payload(**overrides):
    payload = {
        "connection_status": [{**CONNECTION, "source_name": "asana", "destination_name": "bq", "status": "active"}],
        "running_jobs": 0, "job_counts": {k: 0 for k in ("failed_last_1h", "failed_last_24h",
                                                         "succeeded_last_24h", "cancelled_last_24h")},
        "last_sync_stats": [{**CONNECTION, "duration_seconds": 12, "records_committed": 5}],
        "attempt_rows_24h": [{**CONNECTION, "attempt_id": 1, "attempt_status": "succeeded", "volume_rows": 5,
                              "failure_type": "none"}],
        "daily_counts_60d": [{**CONNECTION, "day": "2026-11-28", "total_attempts": 3, "volume_rows": 90,
                              "records_committed": 80, "duration_total_seconds": 300, "duration_max_seconds": 200,
                              "duration_avg_seconds": 100}],
        "period_comparison": [{**CONNECTION, "period": "today", "attempts": 3, "volume_rows": 90, "duration_seconds": 300},
                              {**CONNECTION, "period": "two_weeks_ago", "attempts": 2, "volume_rows": 40,
                               "duration_seconds": 250}],
        "pair_aggregations": [],
        "table_daily": [{**CONNECTION, "stream_namespace": "default", "stream": "tasks", "day": "2026-11-28",
                         "records_committed": 70, "bytes_committed": 900}],
        "table_last_success": [{**CONNECTION, "stream_namespace": "default", "stream": "tasks",
                                "last_success_timestamp": 1795858089.5, "records_committed": 70}],
        "connection_last_success": [{**CONNECTION, "last_success_timestamp": 1795858089.5}],
    }
    payload.update(overrides)
    return payload


def _series(manager):
    out = {}
    for family in manager.registry.collect():
        for sample in family.samples:
            out.setdefault(sample.name, []).append((sample.labels, sample.value))
    return out


def test_every_connection_series_has_the_connection_name(manager):
    manager._apply_payload_locked(_payload())
    for name, samples in _series(manager).items():
        for labels, _ in samples:
            if "connection_id" in labels:
                assert labels["connection_name"] == "Asana → BigQuery", name


def test_daily_and_period_values(manager):
    manager._apply_payload_locked(_payload())
    series = _series(manager)
    assert series["airbyte_daily_duration_total_seconds"][0][1] == 300
    assert series["airbyte_daily_records_committed"][0][1] == 80
    assert series["airbyte_daily_duration_seconds"][0][1] == 100
    periods = {labels["period"]: value for labels, value in series["airbyte_period_volume_rows"]}
    assert periods == {"today": 90, "two_weeks_ago": 40}


def test_windows_that_disappear_are_removed(manager):
    manager._apply_payload_locked(_payload())
    manager._apply_payload_locked(_payload(period_comparison=[], daily_counts_60d=[]))
    series = _series(manager)
    assert "airbyte_period_attempts" not in series and "airbyte_daily_volume_rows" not in series


def test_timezone_must_be_real(monkeypatch):
    for key, value in {"AIRBYTE_DB_HOST": "db", "AIRBYTE_DB_NAME": "a", "AIRBYTE_DB_USER": "u",
                       "AIRBYTE_DB_PASSWORD": "p", "METRICS_TIMEZONE": "Mars/Base"}.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        Settings()


def test_tables_and_freshness(manager):
    manager._apply_payload_locked(_payload())
    series = _series(manager)
    labels, value = series["airbyte_table_daily_records_committed"][0]
    assert (labels["stream"], labels["day"], value) == ("tasks", "2026-11-28", 70)
    assert series["airbyte_table_last_success_timestamp_seconds"][0][1] == 1795858089.5
    assert series["airbyte_connection_last_success_timestamp_seconds"][0][0]["connection_name"] == "Asana → BigQuery"
    manager._apply_payload_locked(_payload(table_daily=[], table_last_success=[]))
    assert "airbyte_table_daily_records_committed" not in _series(manager)


def test_running_jobs_and_baseline(manager):
    manager._apply_payload_locked(_payload(
        running_job_starts=[
            {**CONNECTION, "job_id": "41", "config_type": "sync", "started_timestamp": 1795850000.0,
             "long_running": False},
            {**CONNECTION, "job_id": "42", "config_type": "refresh", "started_timestamp": 1795851000.0,
             "long_running": True},
        ],
        job_duration_baseline=[{**CONNECTION, "config_type": "sync", "runs": 12, "p95_seconds": 900.0}],
    ))
    series = _series(manager)
    started = {s[0]["job_id"]: s for s in series["airbyte_job_running_started_timestamp_seconds"]}
    assert started["41"][1] == 1795850000.0
    assert started["41"][0]["long_running"] == "false"
    assert started["42"][0]["long_running"] == "true"
    assert started["42"][0]["config_type"] == "refresh"
    [(labels, value)] = series["airbyte_job_duration_p95_seconds"]
    assert (labels["config_type"], value) == ("sync", 900.0)

    manager._apply_payload_locked(_payload(running_job_starts=[], job_duration_baseline=[]))
    series = _series(manager)
    assert "airbyte_job_running_started_timestamp_seconds" not in series
    assert "airbyte_job_duration_p95_seconds" not in series


def test_first_attempts_of_different_jobs_do_not_overwrite_each_other(manager):
    rows = [{**CONNECTION, "job_id": job, "attempt_id": 1, "attempt_status": status, "failure_type": "none",
             "attempt_running": status == "running"} for job, status in (("2", "running"), ("1", "succeeded"))]
    manager._apply_payload_locked(_payload(attempt_rows_24h=rows))
    running = {s[0]["job_id"]: s[1] for s in _series(manager)["airbyte_attempt_running"]}
    assert running == {"2": 1.0, "1": 0.0}
