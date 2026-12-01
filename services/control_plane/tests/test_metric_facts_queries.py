import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.config import settings
from app.models.metric_facts import AirflowTaskInstanceFact
from app.services import platform_metrics
from app.services.metric_facts import store
from metric_facts_db import FactsDb, assert_parity, facts, install, seed_random  # noqa: F401

NOW = datetime(2026, 12, 3, 10, 17, tzinfo=timezone.utc)

FROZEN_FAMILIES = [
    ("fast2dev_airflow_dag_info", "Airflow DAGs known to the scheduler.", ["dag_id", "paused", "import_error"]),
    ("fast2dev_airflow_import_errors", "DAG files that fail to import.", []),
    ("fast2dev_airflow_dag_runs", "DAG runs per day and state (last 35 days).", ["dag_id", "state", "day"]),
    ("fast2dev_airflow_dag_run_duration_seconds",
     "Run time of finished DAG runs per local start day (last 35 days).", ["dag_id", "day", "stat"]),
    ("fast2dev_airflow_dag_period_runs",
     "DAG runs started from local midnight to the same time of day, today and 1, 7, 14 days back.",
     ["dag_id", "state", "period"]),
    ("fast2dev_airflow_dag_period_run_seconds",
     "Run time of DAG runs that started and finished inside the period window.", ["dag_id", "period"]),
    ("fast2dev_airflow_dag_last_run_state", "State of the latest DAG run.", ["dag_id", "state"]),
    ("fast2dev_airflow_dag_last_run_duration_seconds", "Duration of the latest finished DAG run.", ["dag_id"]),
    ("fast2dev_airflow_dag_last_success_timestamp_seconds", "End time of the latest successful run.", ["dag_id"]),
    ("fast2dev_airflow_task_runs_24h", "Task instances started in the last 24h by state.",
     ["dag_id", "task_id", "state"]),
    ("fast2dev_airflow_task_retried_24h", "Task instances that needed more than one try (last 24h).",
     ["dag_id", "task_id"]),
    ("fast2dev_airflow_task_duration_seconds_24h", "Task duration over the last 24h.", ["dag_id", "task_id", "stat"]),
    ("fast2dev_airflow_task_runs_month", "Task instances started this calendar month (UTC) by state.",
     ["dag_id", "state"]),
    ("fast2dev_airflow_task_tries_month", "Task attempts this calendar month, retries included.", ["dag_id"]),
    ("fast2dev_airflow_task_daily_duration_seconds",
     "Run time of finished task instances per local start day (last 31 days): sum, max, and count of task instances.",
     ["dag_id", "task_id", "day", "stat"]),
    ("fast2dev_airflow_queue_wait_seconds_24h", "Average time tasks waited in the queue (last 24h).", ["dag_id"]),
]


def keyed(rows):
    return {tuple(labels): value for labels, value in rows}


@pytest.mark.parametrize("zone", ["UTC", "Europe/Vilnius", "Asia/Kolkata"])
@pytest.mark.parametrize("now", [NOW, datetime(2026, 10, 31, 23, 5, tzinfo=timezone.utc)])
def test_stored_facts_give_the_same_samples_as_the_full_read(facts, monkeypatch, zone, now):
    monkeypatch.setattr(settings, "metrics_timezone", zone)
    seed_random(facts.airflow, now)
    assert facts.sync(now).backlog is False
    assert_parity(facts, now)


def test_parity_holds_after_changes_deletions_and_a_repair_pass(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "Europe/Vilnius")
    a = facts.airflow
    seed_random(a, NOW)
    facts.sync(NOW)
    later = NOW + timedelta(minutes=2)
    for item in a.runs[:40]:
        if item["start_date"]:
            a.touch(item, later, state="success", end_date=later)
    for item in a.tis[:60]:
        if item["start_date"]:
            a.touch(item, later, state="failed", try_number=4, duration=12.5)
    facts.sync(later)
    assert_parity(facts, later)
    a.delete_run("etl_sales", "run_3")
    a.delete_dag("e2e_branch_1")
    for minutes in (4, 6, 14):
        facts.sync(NOW + timedelta(minutes=minutes))
    repaired = NOW + timedelta(hours=25)
    recent = repaired - timedelta(hours=1)
    a.add_run("etl_sales", "run_recent", start=recent, end=recent + timedelta(minutes=5))
    a.add_ti("etl_sales", "run_recent", "load", start=recent, try_number=2, duration=20.0,
             queued=recent - timedelta(seconds=8))
    facts.sync(repaired)
    assert_parity(facts, repaired)


@pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata"])
def test_start_later_than_tomorrow_is_counted_on_its_own_day(facts, monkeypatch, zone):
    monkeypatch.setattr(settings, "metrics_timezone", zone)
    a = facts.airflow
    seed_random(a, NOW)
    ahead = NOW + timedelta(days=2, hours=1)
    a.add_run("etl_sales", "ahead_done", start=ahead, end=ahead + timedelta(seconds=90), state="success", updated=NOW)
    a.add_run("etl_sales", "ahead_open", start=ahead + timedelta(days=3), state="running", updated=NOW)
    for n, duration in enumerate((12.0, 30.0)):
        a.add_ti("etl_sales", "ahead_done", "extract", map_index=n, start=ahead, duration=duration, updated=NOW)
    facts.sync(NOW)
    assert_parity(facts, NOW)
    samples = facts.samples(NOW)
    day = platform_metrics._day(ahead)
    assert keyed(samples["fast2dev_airflow_dag_runs"])[("etl_sales", "success", day)] == 1
    assert keyed(samples["fast2dev_airflow_dag_runs"])[
        ("etl_sales", "running", platform_metrics._day(ahead + timedelta(days=3)))] == 1
    assert keyed(samples["fast2dev_airflow_dag_run_duration_seconds"])[("etl_sales", day, "max")] == 90.0
    daily = keyed(samples["fast2dev_airflow_task_daily_duration_seconds"])
    assert (daily[("etl_sales", "extract", day, "sum")], daily[("etl_sales", "extract", day, "max")],
            daily[("etl_sales", "extract", day, "count")]) == (42.0, 30.0, 2)


@pytest.mark.parametrize("day", [datetime(2026, 3, 29), datetime(2026, 10, 25)])
def test_day_buckets_match_the_day_label_across_dst_changes(monkeypatch, day):
    monkeypatch.setattr(settings, "metrics_timezone", "Europe/Vilnius")
    tz = ZoneInfo("Europe/Vilnius")
    first = day.replace(tzinfo=timezone.utc) - timedelta(days=2)
    buckets = store.buckets_between(first, first + timedelta(days=4), tz)
    assert [b[1] for b in buckets[1:]] == [b[2] for b in buckets[:-1]]
    lengths = {(end - start).total_seconds() / 3600 for _label, start, end in buckets}
    assert lengths == {24.0, 23.0} or lengths == {24.0, 25.0}
    for hour in range(4 * 24 * 2):
        ts = first + timedelta(minutes=30 * hour)
        labels = [label for label, start, end in buckets if start <= ts < end]
        assert labels == [platform_metrics._day(ts)]


@pytest.mark.parametrize("zone,counted", [("Europe/Vilnius", True), ("UTC", False)])
def test_month_starts_at_local_midnight(facts, monkeypatch, zone, counted):
    monkeypatch.setattr(settings, "metrics_timezone", zone)
    now = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
    facts.airflow.add_ti("etl", "r1", "load", start=datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc),
                         try_number=3, duration=4.0)
    facts.sync(now)
    samples = facts.samples(now)
    assert samples["fast2dev_airflow_task_runs_month"] == ([(["etl", "success"], 1)] if counted else [])
    assert samples["fast2dev_airflow_task_tries_month"] == ([(["etl"], 3)] if counted else [])
    day = "2026-12-01" if counted else "2026-11-30"
    assert keyed(samples["fast2dev_airflow_task_daily_duration_seconds"])[("etl", "load", day, "sum")] == 4.0


def test_daily_window_is_the_earlier_of_month_start_and_31_days(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    a.add_ti("etl", "r1", "load", start=NOW - timedelta(days=33), duration=9.0)
    a.add_ti("etl", "r2", "load", start=NOW - timedelta(days=30, hours=23), duration=7.0)
    a.add_ti("etl", "r3", "load", start=NOW - timedelta(hours=1), duration=None)
    facts.sync(NOW)
    assert len(facts.db.rows(AirflowTaskInstanceFact)) == 3
    daily = keyed(facts.samples(NOW)["fast2dev_airflow_task_daily_duration_seconds"])
    assert daily == {("etl", "load", "2026-11-02", "sum"): 7.0, ("etl", "load", "2026-11-02", "max"): 7.0,
                     ("etl", "load", "2026-11-02", "count"): 1}

    start_of_month = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
    a.add_ti("etl", "r4", "load", start=datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc), duration=3.0)
    facts.sync(start_of_month)
    daily = keyed(facts.samples(start_of_month)["fast2dev_airflow_task_daily_duration_seconds"])
    assert ("etl", "load", "2026-12-01", "sum") in daily


def test_last_run_duration_follows_the_latest_run(facts):
    a = facts.airflow
    a.add_run("finished", "r1", start=NOW - timedelta(hours=3), end=NOW - timedelta(hours=2))
    a.add_run("finished", "r2", start=NOW - timedelta(hours=1), state="running")
    a.add_run("skewed", "r1", start=NOW - timedelta(hours=1), end=NOW - timedelta(hours=1, seconds=4), state=None)
    facts.sync(NOW)
    samples = facts.samples(NOW)
    assert keyed(samples["fast2dev_airflow_dag_last_run_state"]) == {("finished", "running"): 1,
                                                                    ("skewed", "unknown"): 1}
    assert samples["fast2dev_airflow_dag_last_run_duration_seconds"] == [(["skewed"], -4.0)]
    assert samples["fast2dev_airflow_dag_last_success_timestamp_seconds"] == [
        (["finished"], (NOW - timedelta(hours=2)).timestamp())]
    assert not [labels for labels, _v in samples["fast2dev_airflow_dag_run_duration_seconds"] if labels[0] == "skewed"]


def test_latest_run_tie_uses_the_lowest_run_id(facts):
    a = facts.airflow
    start = NOW - timedelta(hours=1)
    a.add_run("etl", "b", start=start, state="failed")
    a.add_run("etl", "a", start=start, state="success", end=start + timedelta(seconds=9))
    facts.sync(NOW)
    samples = facts.samples(NOW)
    assert samples["fast2dev_airflow_dag_last_run_state"] == [(["etl", "success"], 1)]
    assert samples["fast2dev_airflow_dag_last_run_duration_seconds"] == [(["etl"], 9.0)]


def test_period_run_seconds_needs_a_finished_run(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    a.add_run("open", "r1", start=NOW - timedelta(hours=1), state="running")
    a.add_run("instant", "r1", start=NOW - timedelta(hours=2), end=NOW - timedelta(hours=2))
    a.add_run("late", "r1", start=NOW - timedelta(days=1, hours=1), end=NOW - timedelta(days=1) + timedelta(hours=1))
    a.add_run("skewed", "r1", start=NOW - timedelta(hours=2), end=NOW - timedelta(hours=3), state="failed")
    facts.sync(NOW)
    samples = facts.samples(NOW)
    assert keyed(samples["fast2dev_airflow_dag_period_run_seconds"]) == {("instant", "today"): 0.0}
    assert keyed(samples["fast2dev_airflow_dag_period_runs"]) == {
        ("open", "running", "today"): 1, ("instant", "success", "today"): 1, ("late", "running", "yesterday"): 1,
        ("skewed", "failed", "today"): 1}


E2E = [{"name": "e2e"}, {"name": "review"}]
GROUP, ALL_TASKS = store.E2E_DAG_ID, store.E2E_TASK_ID


def group_rows(samples, name):
    return {tuple(labels[1:]): value for labels, value in samples[f"fast2dev_airflow_{name}"]
            if labels and labels[0] == GROUP}


def fresh_samples(monkeypatch, seed, now=NOW):
    db = FactsDb(os.getenv("METRIC_FACTS_PG_URL"))
    try:
        other = install(monkeypatch, db)
        seed(other.airflow)
        other.sync(now)
        return other.samples(now)
    finally:
        db.close()


def test_e2e_branches_export_a_constant_number_of_series(monkeypatch):
    def seed(count):
        def fill(a):
            for n in range(count):
                branch = f"e2e_feature_{n}"
                a.add_dag(branch, tags=E2E)
                a.add_run(branch, "r1", start=NOW - timedelta(hours=2), end=NOW - timedelta(hours=1))
                a.add_run(branch, "r2", start=NOW - timedelta(days=1, hours=1), state="failed",
                          end=NOW - timedelta(days=1))
                a.add_ti(branch, "r1", "dbt_build", start=NOW - timedelta(hours=2), try_number=2, duration=42.0,
                         queued=NOW - timedelta(hours=2, seconds=5))
                a.add_ti(branch, "r1", f"model_{branch}", start=NOW - timedelta(hours=2), state="failed",
                         duration=7.0)
        return fill

    totals = {}
    for count in (1, 3, 10):
        samples = fresh_samples(monkeypatch, seed(count))
        assert len(samples) == 16
        totals[count] = sum(len(rows) for rows in samples.values())
        for name, labels, rows in [(n, l, r) for n, _d, l, r in platform_metrics._airflow_samples(
                {n.removeprefix("fast2dev_airflow_"): r for n, r in samples.items()})]:
            for values, _v in rows:
                row = dict(zip(labels, values))
                assert row.get("dag_id", GROUP) == GROUP, name
                assert row.get("task_id", ALL_TASKS) == ALL_TASKS, name
                assert not [v for v in values if "feature" in v], name
    assert totals[1] == totals[3] == totals[10] and totals[1] > 0


def test_e2e_group_values(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    for branch in ("e2e_a", "e2e_b"):
        a.add_dag(branch, tags=E2E)
    a.add_run("e2e_a", "r1", start=NOW - timedelta(hours=2), end=NOW - timedelta(hours=2) + timedelta(seconds=100))
    a.add_run("e2e_b", "r1", start=NOW - timedelta(hours=3), end=NOW - timedelta(hours=3) + timedelta(seconds=300))
    a.add_run("e2e_b", "r2", start=NOW - timedelta(hours=1), state="running")
    a.add_ti("e2e_a", "r1", "t_a", start=NOW - timedelta(hours=2), duration=10.0,
             queued=NOW - timedelta(hours=2, seconds=4))
    a.add_ti("e2e_b", "r1", "t_b", start=NOW - timedelta(hours=3), duration=30.0,
             queued=NOW - timedelta(hours=3, seconds=8))
    a.add_ti("e2e_b", "r2", "t_c", start=NOW - timedelta(hours=1), state="running")
    facts.sync(NOW)
    samples = facts.samples(NOW)
    day = "2026-12-03"
    assert group_rows(samples, "dag_runs") == {("success", day): 2, ("running", day): 1}
    assert group_rows(samples, "dag_run_duration_seconds") == {(day, "sum"): 400.0, (day, "avg"): 200.0,
                                                               (day, "max"): 300.0}
    assert group_rows(samples, "dag_period_runs") == {("success", "today"): 2, ("running", "today"): 1}
    assert group_rows(samples, "dag_period_run_seconds") == {("today",): 400.0}
    assert group_rows(samples, "task_runs_24h") == {(ALL_TASKS, "success"): 2, (ALL_TASKS, "running"): 1}
    assert group_rows(samples, "task_retried_24h") == {}
    assert group_rows(samples, "task_duration_seconds_24h") == {(ALL_TASKS, "avg"): 20.0, (ALL_TASKS, "max"): 30.0}
    assert group_rows(samples, "queue_wait_seconds_24h") == {(): 6.0}
    assert group_rows(samples, "task_runs_month") == {("success",): 2, ("running",): 1}
    assert group_rows(samples, "task_tries_month") == {(): 3}
    assert group_rows(samples, "task_daily_duration_seconds") == {
        (ALL_TASKS, day, "sum"): 40.0, (ALL_TASKS, day, "max"): 30.0, (ALL_TASKS, day, "count"): 2}
    for name, rows in samples.items():
        assert not [labels for labels, _v in rows if labels and labels[0] in ("e2e_a", "e2e_b")], name


def test_e2e_group_last_run_state(facts):
    a = facts.airflow
    for branch in ("e2e_a", "e2e_b"):
        a.add_dag(branch, tags=E2E)
    a.add_run("e2e_a", "r1", start=NOW - timedelta(hours=3), end=NOW - timedelta(hours=2, minutes=30), state="failed")
    a.add_run("e2e_b", "r0", start=NOW - timedelta(hours=5), end=NOW - timedelta(hours=4))
    a.add_run("e2e_b", "r1", start=NOW - timedelta(hours=1), state="running")
    facts.sync(NOW)

    def group(now):
        samples = facts.samples(now)
        assert group_rows(samples, "dag_last_success_timestamp_seconds") == {}
        assert {labels[0] for labels, _v in samples["fast2dev_airflow_dag_last_run_state"]} == {GROUP}
        return (samples["fast2dev_airflow_dag_last_run_state"],
                group_rows(samples, "dag_last_run_duration_seconds"))

    assert group(NOW) == ([([GROUP, "failed"], 1)], {})

    later = NOW + timedelta(minutes=2)
    a.add_run("e2e_a", "r2", start=NOW - timedelta(minutes=30), end=NOW - timedelta(minutes=20), updated=later)
    facts.sync(later)
    assert group(later) == ([([GROUP, "success"], 1)], {(): 600.0})

    latest = NOW + timedelta(minutes=4)
    tie = NOW - timedelta(minutes=10)
    a.add_run("e2e_b", "r3", start=tie, state="running", updated=latest)
    a.add_run("e2e_a", "r3", start=tie, state="queued", updated=latest)
    facts.sync(latest)
    assert group(latest) == ([([GROUP, "queued"], 1)], {})


def test_e2e_group_dag_info_counts_dags(facts):
    a = facts.airflow
    a.add_dag("etl")
    a.add_dag("etl_paused", is_paused=True)
    a.add_dag("e2e_a", tags=E2E)
    a.add_dag("e2e_b", tags=E2E, is_paused=True)
    a.add_dag("e2e_c", tags=E2E)
    facts.sync(NOW)
    assert facts.samples(NOW)["fast2dev_airflow_dag_info"] == [
        (["etl", "false", "false"], 1), (["etl_paused", "true", "false"], 1),
        ([GROUP, "false", "false"], 2), ([GROUP, "true", "false"], 1)]


def test_production_series_unchanged_next_to_e2e(monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "Europe/Vilnius")

    def with_e2e(a):
        seed_random(a, NOW)
        for n in range(3):
            branch = f"a_e2e_feature_{n}"
            a.add_dag(branch, tags=E2E, is_paused=n == 0)
            for r, hours in enumerate((1, 30, 200)):
                start = NOW - timedelta(hours=hours)
                a.add_run(branch, f"r{r}", start=start, end=start + timedelta(minutes=5), state="failed")
                a.add_ti(branch, f"r{r}", "extract", start=start, try_number=3, duration=900.5,
                         queued=start - timedelta(seconds=30))

    alone = fresh_samples(monkeypatch, lambda a: seed_random(a, NOW))
    beside = fresh_samples(monkeypatch, with_e2e)
    assert set(alone) == set(beside) and len(alone) == 16
    grouped = 0
    for name, rows in beside.items():
        production = [(labels, value) for labels, value in rows if not labels or labels[0] != GROUP]
        grouped += len(rows) - len(production)
        assert not [labels for labels, _v in rows if labels and labels[0].startswith("a_e2e_feature")], name
        want = keyed(alone[name])
        assert len(production) == len(alone[name]) and set(keyed(production)) == set(want), name
        assert keyed(production) == pytest.approx(want, rel=1e-9, abs=1e-6), name
    assert grouped > 0
    assert [row for row in beside["fast2dev_airflow_dag_info"] if row[0][0] != GROUP] == alone[
        "fast2dev_airflow_dag_info"]


def test_only_both_tags_group_a_dag(facts):
    a = facts.airflow
    tags = {"only_e2e": [{"name": "e2e"}], "only_review": [{"name": "review"}], "untagged": None,
            "plain_strings": ["e2e", "review"], "other_tags": [{"name": "e2e"}, {"name": "nightly"}, {}]}
    for dag_id, value in tags.items():
        a.add_dag(dag_id, tags=value)
        a.add_run(dag_id, "r1", start=NOW - timedelta(hours=2), end=NOW - timedelta(hours=1))
        a.add_ti(dag_id, "r1", "load", start=NOW - timedelta(hours=2), duration=5.0)
    facts.sync(NOW)
    samples = facts.samples(NOW)
    for name in ("dag_info", "dag_runs", "dag_last_run_state", "dag_last_success_timestamp_seconds", "task_runs_24h",
                 "task_runs_month", "task_daily_duration_seconds"):
        assert {labels[0] for labels, _v in samples[f"fast2dev_airflow_{name}"]} == set(tags), name
    assert {labels[1] for labels, _v in samples["fast2dev_airflow_task_runs_24h"]} == {"load"}


def test_e2e_group_shrinks_when_a_branch_is_deleted(facts, monkeypatch):
    monkeypatch.setattr(settings, "metrics_timezone", "UTC")
    a = facts.airflow
    for branch, duration in (("e2e_a", 10.0), ("e2e_b", 30.0)):
        a.add_dag(branch, tags=E2E)
        a.add_run(branch, "r1", start=NOW - timedelta(hours=2), end=NOW - timedelta(hours=1), state="failed")
        a.add_ti(branch, "r1", f"model_{branch}", start=NOW - timedelta(hours=2), duration=duration)
    facts.sync(NOW)
    day = "2026-12-03"
    assert group_rows(facts.samples(NOW), "task_daily_duration_seconds")[(ALL_TASKS, day, "sum")] == 40.0

    a.delete_dag("e2e_a")
    for seconds in (120, 240):
        facts.sync(NOW + timedelta(seconds=seconds))
    waiting = facts.samples(NOW + timedelta(seconds=240))
    assert group_rows(waiting, "dag_info") == {("false", "false"): 2}
    assert group_rows(waiting, "dag_runs") == {("failed", day): 2}
    facts.sync(NOW + timedelta(seconds=720))
    samples = facts.samples(NOW + timedelta(seconds=720))
    assert group_rows(samples, "dag_info") == {("false", "false"): 1}
    assert group_rows(samples, "dag_runs") == {("failed", day): 1}
    assert group_rows(samples, "task_runs_24h") == {(ALL_TASKS, "success"): 1}
    assert group_rows(samples, "task_daily_duration_seconds") == {
        (ALL_TASKS, day, "sum"): 30.0, (ALL_TASKS, day, "max"): 30.0, (ALL_TASKS, day, "count"): 1}

    a.delete_dag("e2e_b")
    for seconds in (840, 960, 1440):
        facts.sync(NOW + timedelta(seconds=seconds))
    samples = facts.samples(NOW + timedelta(seconds=1440))
    for name, rows in samples.items():
        assert not [labels for labels, _v in rows if labels], name


def test_never_listed_dag_is_not_exported(facts):
    a = facts.airflow
    a.add_dag("etl")
    facts.sync(NOW)
    a.listing = lambda: [dict(a.dags["etl"])]
    start, seen = NOW + timedelta(seconds=30), NOW + timedelta(seconds=60)
    a.add_run("ghost", "r1", start=start, end=start + timedelta(seconds=5), updated=seen)
    a.add_ti("ghost", "r1", "load", start=start, duration=5.0, updated=seen)
    first = NOW + timedelta(seconds=120)
    facts.sync(first)
    assert facts.db.dag("ghost")["last_seen_at"] is None
    assert len(facts.db.rows(AirflowTaskInstanceFact)) == 1
    for name, rows in facts.samples(first).items():
        assert not [labels for labels, _v in rows if labels and labels[0] in ("ghost", GROUP)], name

    a.listing = None
    second = NOW + timedelta(seconds=240)
    facts.sync(second)
    samples = facts.samples(second)
    for name in ("dag_info", "dag_runs", "dag_last_run_state", "dag_last_success_timestamp_seconds", "task_runs_24h",
                 "task_daily_duration_seconds"):
        assert "ghost" in {labels[0] for labels, _v in samples[f"fast2dev_airflow_{name}"]}, name


def test_metric_names_help_and_labels_are_unchanged():
    families = {key: [] for key, _doc, _labels in platform_metrics._AIRFLOW_FAMILIES}
    samples = platform_metrics._airflow_samples(families)
    assert [(name, doc, labels) for name, doc, labels, _rows in samples] == FROZEN_FAMILIES
