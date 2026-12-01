"""The frozen first-terminal outcome survives a later manual mark-success in Airflow.

These families (``dag_run_outcomes``, ``task_run_outcomes_month``) are what the landing-page
reliability tiles read, so marking a failed run as success afterwards must not heal the month
back to 100%. The live mirror (``dag_runs``, ``dag_last_run_state``, ``task_runs_month``) still
follows Airflow's current state.
"""
from datetime import timedelta, timezone
from datetime import datetime

from app.config import settings
from app.models.metric_facts import AirflowDagRunFact, AirflowTaskInstanceFact
from app.services import platform_metrics
from metric_facts_db import facts  # noqa: F401

NOW = datetime(2026, 12, 3, 10, 17, tzinfo=timezone.utc)


def outcomes(facts, now):
    """The outcome families as {name: {labels: value}}."""
    families = facts.metrics(now).families
    return {name: {tuple(labels): value for labels, value in rows}
            for name, _doc, _labels, rows in platform_metrics._airflow_outcome_samples(families)}


def live(facts, now):
    return {name: {tuple(labels): value for labels, value in rows} for name, rows in facts.samples(now).items()}


def row(facts, model):
    return facts.db.rows(model)[0]


def test_mark_success_does_not_heal_the_frozen_outcome(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    start = NOW - timedelta(hours=2)
    run = a.add_run("etl", "r1", start=start, end=start + timedelta(minutes=5), state="failed")
    ti = a.add_ti("etl", "r1", "load", start=start, end=start + timedelta(minutes=4), state="failed", duration=12.0)
    facts.sync(NOW)
    day = platform_metrics._day(start)

    out = outcomes(facts, NOW)
    assert out["fast2dev_airflow_dag_run_outcomes"][("etl", "failed", day)] == 1
    assert out["fast2dev_airflow_task_run_outcomes_month"][("etl", "failed")] == 1
    assert row(facts, AirflowDagRunFact)["first_terminal_state"] == "failed"
    assert row(facts, AirflowTaskInstanceFact)["first_terminal_state"] == "failed"

    # The team resolves the issue and marks the run and task as success in Airflow.
    later = NOW + timedelta(minutes=10)
    a.touch(run, later, state="success")
    a.touch(ti, later, state="success")
    facts.sync(later)

    # Live mirror heals...
    lv = live(facts, later)
    assert lv["fast2dev_airflow_dag_runs"][("etl", "success", day)] == 1
    assert ("etl", "failed", day) not in lv["fast2dev_airflow_dag_runs"]
    assert lv["fast2dev_airflow_dag_last_run_state"] == {("etl", "success"): 1}
    assert lv["fast2dev_airflow_task_runs_month"][("etl", "success")] == 1

    # ...but the frozen reliability outcome keeps the failure.
    out = outcomes(facts, later)
    assert out["fast2dev_airflow_dag_run_outcomes"] == {("etl", "failed", day): 1}
    assert out["fast2dev_airflow_task_run_outcomes_month"] == {("etl", "failed"): 1}
    assert row(facts, AirflowDagRunFact)["first_terminal_state"] == "failed"
    assert row(facts, AirflowTaskInstanceFact)["first_terminal_state"] == "failed"


def test_outcome_is_set_only_once_a_run_finishes(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    start = NOW - timedelta(minutes=30)
    run = a.add_run("etl", "r1", start=start, state="running")
    facts.sync(NOW)
    assert row(facts, AirflowDagRunFact)["first_terminal_state"] is None
    assert outcomes(facts, NOW)["fast2dev_airflow_dag_run_outcomes"] == {}

    later = NOW + timedelta(minutes=5)
    a.touch(run, later, state="success", end_date=later)
    facts.sync(later)
    day = platform_metrics._day(start)
    assert row(facts, AirflowDagRunFact)["first_terminal_state"] == "success"
    assert outcomes(facts, later)["fast2dev_airflow_dag_run_outcomes"] == {("etl", "success", day): 1}


def test_upstream_failed_counts_and_skipped_does_not_freeze(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    start = NOW - timedelta(hours=1)
    a.add_run("etl", "r1", start=start, end=start + timedelta(minutes=1), state="success")
    a.add_ti("etl", "r1", "blocked", start=start, end=start + timedelta(seconds=1), state="upstream_failed")
    a.add_ti("etl", "r1", "skip", map_index=0, start=start, end=start + timedelta(seconds=1), state="skipped")
    facts.sync(NOW)
    out = outcomes(facts, NOW)["fast2dev_airflow_task_run_outcomes_month"]
    assert out == {("etl", "upstream_failed"): 1}
