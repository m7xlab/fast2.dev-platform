import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from prometheus_client import CollectorRegistry, generate_latest

import reference_metrics
from app.services import platform_metrics
from metric_facts_db import facts  # noqa: F401


def _collect(facts):
    return {name: rows for name, _, _, rows in asyncio.run(platform_metrics._collect_airflow())}


def test_airflow_aggregation(facts):
    now = datetime.now(timezone.utc)
    a = facts.airflow
    a.add_dag("etl")
    a.import_errors = 2
    a.add_run("etl", "r1", state="success", start=now - timedelta(hours=3), end=now - timedelta(hours=2))
    a.add_run("etl", "r2", state="failed", start=now - timedelta(hours=1), end=now - timedelta(minutes=30))
    a.add_ti("etl", "r2", "load", state="failed", try_number=2, duration=30.0,
             start=now - timedelta(minutes=50), queued=now - timedelta(minutes=51))
    a.add_ti("etl", "r1", "load", state="success", try_number=1, duration=10.0,
             start=now - timedelta(hours=3), queued=now - timedelta(hours=3, seconds=30))
    samples = _collect(facts)

    assert samples["fast2dev_airflow_import_errors"] == [([], 2.0)]
    assert (["etl", "failed"], 1) in samples["fast2dev_airflow_dag_last_run_state"]
    assert sum(v for labels, v in samples["fast2dev_airflow_dag_runs"] if labels[1] == "success") == 1
    assert dict((tuple(l), v) for l, v in samples["fast2dev_airflow_task_runs_24h"])[("etl", "load", "failed")] == 1
    assert samples["fast2dev_airflow_task_retried_24h"] == [(["etl", "load"], 1)]
    durations = dict((tuple(l), v) for l, v in samples["fast2dev_airflow_task_duration_seconds_24h"])
    assert durations[("etl", "load", "avg")] == 20.0 and durations[("etl", "load", "max")] == 30.0
    assert "airflow" not in platform_metrics._hurry


def test_failed_source_keeps_last_values_and_reports_down(monkeypatch):
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("boom")
        return [("fast2dev_test_metric", "doc", ["x"], [(["a"], 5)])]

    monkeypatch.setattr(platform_metrics, "SOURCES", {"test": flaky})
    platform_metrics._snapshot.clear()
    platform_metrics._health.clear()
    asyncio.run(platform_metrics.refresh_once())
    asyncio.run(platform_metrics.refresh_once())

    registry = CollectorRegistry(auto_describe=False)
    registry.register(platform_metrics.PlatformCollector())
    text = generate_latest(registry).decode()
    assert 'fast2dev_test_metric{x="a"} 5.0' in text
    assert 'fast2dev_exporter_up{source="test"} 0.0' in text


def test_days_and_periods_follow_the_metrics_time_zone(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "metrics_timezone", "Europe/Vilnius")
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    late_night = datetime(2026, 11, 27, 22, 30, tzinfo=timezone.utc)
    assert platform_metrics._day(late_night) == "2026-11-28"

    runs = [
        ("etl", "success", late_night, late_night + timedelta(minutes=10)),
        ("etl", "failed", now - timedelta(days=14, hours=1), now - timedelta(days=14, minutes=30)),
        ("etl", "success", now - timedelta(days=14, minutes=20), now - timedelta(days=14) + timedelta(minutes=5)),
        ("etl", "success", now - timedelta(days=14) + timedelta(hours=1), now - timedelta(days=14) + timedelta(hours=2)),
    ]
    durations, period_runs, period_seconds = reference_metrics.run_rollups(runs, now)
    by_day = {tuple(l): v for l, v in durations}
    assert by_day[("etl", "2026-11-28", "sum")] == 600
    runs_by = {tuple(l): v for l, v in period_runs}
    assert runs_by[("etl", "success", "today")] == 1
    assert runs_by[("etl", "failed", "two_weeks_ago")] == 1
    assert runs_by[("etl", "running", "two_weeks_ago")] == 1
    assert ("etl", "success", "two_weeks_ago") not in runs_by
    assert {tuple(l): v for l, v in period_seconds}[("etl", "two_weeks_ago")] == 1800


def test_unknown_time_zone_falls_back_to_utc(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "metrics_timezone", "Mars/Base")
    assert platform_metrics._day(datetime(2026, 11, 27, 22, 30, tzinfo=timezone.utc)) == "2026-11-27"


def test_airflow_publishes_run_time_per_day_and_periods(facts):
    now = datetime.now(timezone.utc)
    facts.airflow.add_run("etl", "r1", state="success", start=now - timedelta(minutes=30),
                          end=now - timedelta(minutes=20))
    samples = _collect(facts)
    assert any(l[2] == "max" and abs(v - 600) < 1 for l, v in samples["fast2dev_airflow_dag_run_duration_seconds"])
    seconds = {l[1]: v for l, v in samples["fast2dev_airflow_dag_period_run_seconds"]}
    assert seconds and all(abs(v - 600) < 1 for v in seconds.values())
    assert set(seconds) <= {"today", "yesterday"}


def test_task_run_time_per_day(facts, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "metrics_timezone", "Europe/Vilnius")
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    a = facts.airflow
    a.add_ti("etl", "r1", "load", state="success", duration=30.0,
             start=datetime(2026, 11, 27, 22, 30, tzinfo=timezone.utc))
    a.add_ti("etl", "r2", "load", state="failed", duration=10.0,
             start=datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc))
    a.add_ti("etl", "r3", "load", state="success", duration=50.0,
             start=datetime(2026, 10, 30, 9, 0, tzinfo=timezone.utc))
    facts.sync(now)
    samples = facts.samples(now)
    daily = {tuple(l): v for l, v in samples["fast2dev_airflow_task_daily_duration_seconds"]}
    assert daily[("etl", "load", "2026-11-28", "sum")] == 40.0
    assert daily[("etl", "load", "2026-11-28", "count")] == 2
    assert daily[("etl", "load", "2026-10-30", "max")] == 50.0
    assert sum(v for _l, v in samples["fast2dev_airflow_task_runs_month"]) == 2
    history = [c["params"]["start_date_gte"] for c in a.cursor_calls("/dags/~/dagRuns/~/taskInstances")
               if "start_date_lt" in c["params"]]
    assert min(history) == "2026-10-24T12:00:00+00:00" and len(history) == 35


def test_degraded_source_publishes_its_samples_and_reports_down(monkeypatch):
    calls = {"n": 0}

    async def lagging():
        calls["n"] += 1
        rows = [("fast2dev_test_metric", "doc", ["x"], [(["a"], calls["n"])])]
        if calls["n"] > 1:
            raise platform_metrics.SourceDegraded(rows, "sync is behind")
        return rows

    monkeypatch.setattr(platform_metrics, "SOURCES", {"test": lagging})
    platform_metrics._snapshot.clear()
    platform_metrics._health.clear()
    asyncio.run(platform_metrics.refresh_once())
    first_success = platform_metrics._health["test"]["last_success"]
    asyncio.run(platform_metrics.refresh_once())

    registry = CollectorRegistry(auto_describe=False)
    registry.register(platform_metrics.PlatformCollector())
    text = generate_latest(registry).decode()
    assert 'fast2dev_test_metric{x="a"} 2.0' in text
    assert 'fast2dev_exporter_up{source="test"} 0.0' in text
    assert platform_metrics._health["test"]["last_success"] == first_success


def test_failed_sync_still_publishes_samples_from_stored_facts(facts, monkeypatch):
    from app.config import settings
    from app.services.metric_facts import airflow_sync

    now = datetime.now(timezone.utc)
    facts.airflow.add_run("etl", "r1", state="success", start=now - timedelta(hours=2), end=now - timedelta(hours=1))
    assert "fast2dev_airflow_dag_runs" in _collect(facts)

    async def broken(_now):
        raise RuntimeError("airflow is down")

    monkeypatch.setattr(airflow_sync, "sync", broken)
    monkeypatch.setattr(settings, "data_orchestrator_api_url", "http://api-server.svc:8080")
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_airflow())
    assert err.value.reason == "sync failed (http://api-server.svc:8080): RuntimeError('airflow is down')"
    samples = {name: rows for name, _, _, rows in err.value.samples}
    assert len(samples) == 18 and sum(v for _l, v in samples["fast2dev_airflow_dag_runs"]) == 1
    assert sum(v for _l, v in samples["fast2dev_airflow_dag_run_outcomes"]) == 1

    monkeypatch.setattr(platform_metrics, "SOURCES", {"airflow": platform_metrics._collect_airflow})
    platform_metrics._snapshot.clear()
    platform_metrics._health.clear()
    asyncio.run(platform_metrics.refresh_once())
    assert platform_metrics._health["airflow"]["up"] == 0 and len(platform_metrics._snapshot["airflow"]) == 18


def test_store_that_is_not_loaded_reports_down_and_asks_for_a_short_pause(facts, monkeypatch):
    from app.services.metric_facts import airflow_sync

    async def loading(_now):
        return airflow_sync.SyncStatus(backlog=True)

    monkeypatch.setattr(airflow_sync, "sync", loading)
    monkeypatch.setattr(platform_metrics, "_hurry", set())
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_airflow())
    assert err.value.reason == "DAG run history is still loading" and err.value.samples == []
    assert platform_metrics._hurry == {"airflow"}

    async def loaded(_now):
        return airflow_sync.SyncStatus(backlog=False)

    monkeypatch.setattr(airflow_sync, "sync", loaded)
    with pytest.raises(platform_metrics.SourceDegraded):
        asyncio.run(platform_metrics._collect_airflow())
    assert platform_metrics._hurry == set()


def test_failed_sync_ends_the_short_pause(facts, monkeypatch):
    from app.services.metric_facts import airflow_sync

    async def loading(_now):
        return airflow_sync.SyncStatus(backlog=True)

    async def broken(_now):
        raise RuntimeError("airflow down")

    monkeypatch.setattr(platform_metrics, "_hurry", set())
    monkeypatch.setattr(airflow_sync, "sync", loading)
    with pytest.raises(platform_metrics.SourceDegraded):
        asyncio.run(platform_metrics._collect_airflow())
    assert platform_metrics._hurry == {"airflow"}

    monkeypatch.setattr(airflow_sync, "sync", broken)
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_airflow())
    assert "RuntimeError('airflow down')" in err.value.reason
    assert platform_metrics._hurry == set()


def test_lagging_sync_reports_down_with_fresh_samples(facts, monkeypatch):
    from app.services.metric_facts import airflow_sync

    now = datetime.now(timezone.utc)
    facts.airflow.add_run("etl", "r1", state="success", start=now - timedelta(hours=2), end=now - timedelta(hours=1))
    facts.sync(now - timedelta(minutes=20))

    async def idle(_now):
        return airflow_sync.SyncStatus(backlog=False)

    monkeypatch.setattr(airflow_sync, "sync", idle)
    with pytest.raises(platform_metrics.SourceDegraded) as err:
        asyncio.run(platform_metrics._collect_airflow())
    assert err.value.reason.startswith("airflow_dag_runs: last completed sync started at")
    assert len(err.value.samples) == 18


@pytest.mark.parametrize("hurry,pause", [(set(), platform_metrics.REFRESH_SECONDS),
                                         ({"airflow"}, platform_metrics.BACKFILL_PAUSE_SECONDS)])
def test_refresh_loop_pauses_briefly_while_history_is_loading(monkeypatch, hurry, pause):
    pauses = []

    async def no_refresh():
        return None

    async def fake_sleep(seconds):
        pauses.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(platform_metrics, "refresh_once", no_refresh)
    monkeypatch.setattr(platform_metrics, "_hurry", hurry)
    monkeypatch.setattr(platform_metrics.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(platform_metrics.refresh_forever())
    assert pauses == [pause] and (platform_metrics.BACKFILL_PAUSE_SECONDS, platform_metrics.REFRESH_SECONDS) == (5, 120)
