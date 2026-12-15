"""Runs still in progress are exported with their start time, next to the usual run time of the DAG."""
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.services import platform_metrics
from app.services.metric_facts import store
from metric_facts_db import facts  # noqa: F401

NOW = datetime(2026, 12, 3, 10, 17, tzinfo=timezone.utc)
STARTED = "fast2dev_airflow_dag_run_running_started_timestamp_seconds"
P95 = "fast2dev_airflow_dag_run_duration_p95_seconds"


def running(facts, now):
    families = facts.metrics(now).families
    return {name: {tuple(labels): value for labels, value in rows}
            for name, _doc, _labels, rows in platform_metrics._airflow_running_samples(families)}


def test_running_runs_and_usual_run_time(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    a.add_dag("shopify", tags=[{"name": "airbyte"}])
    a.add_dag("full_refresh", tags=[{"name": "long-running"}])
    a.add_dag("e2e_branch_1", tags=[{"name": "e2e"}, {"name": "review"}])
    for day in range(1, 5):
        start = NOW - timedelta(days=day)
        a.add_run("shopify", f"ok{day}", start=start, end=start + timedelta(minutes=10 + day))
    a.add_run("shopify", "failed", start=NOW - timedelta(days=6), end=NOW - timedelta(days=6) + timedelta(hours=3),
              state="failed")
    stuck = NOW - timedelta(hours=5)
    a.add_run("shopify", "stuck", start=stuck, state="running")
    a.add_run("full_refresh", "big", start=NOW - timedelta(hours=3), state="running")
    a.add_run("e2e_branch_1", "ci", start=NOW - timedelta(hours=9), state="running")
    facts.sync(NOW)

    out = running(facts, NOW)
    assert out[STARTED] == {
        ("shopify", "stuck", "false"): stuck.timestamp(),
        ("full_refresh", "big", "true"): (NOW - timedelta(hours=3)).timestamp(),
    }
    # successful runs only: 11, 12, 13 and 14 minutes
    assert out[P95] == {("shopify",): pytest.approx(store.percentile([660, 720, 780, 840], 0.95))}
    assert store.percentile([660, 720, 780, 840], 0.95) == pytest.approx(831.0)


def test_finished_run_leaves_the_running_series(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    start = NOW - timedelta(hours=1)
    run = a.add_run("etl", "r1", start=start, state="running")
    facts.sync(NOW)
    assert running(facts, NOW)[STARTED] == {("etl", "r1", "false"): start.timestamp()}

    later = NOW + timedelta(minutes=5)
    a.touch(run, later, state="success", end_date=later)
    facts.sync(later)
    out = running(facts, later)
    assert out[STARTED] == {}
    assert P95 not in out or out[P95] == {}
