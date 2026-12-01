import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.models.metric_facts import AirflowDagRunFact, AirflowTaskInstanceFact, PlatformSyncState
from app.services.metric_facts import airflow_sync, store
from metric_facts_db import facts, http_error  # noqa: F401

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
RUNS = "/dags/~/dagRuns"
TASKS = "/dags/~/dagRuns/~/taskInstances"


def at(**delta) -> datetime:
    return NOW + timedelta(**delta)


def is_history(call) -> bool:
    return call["fn"] == "cursor_page" and "start_date_lt" in call["params"]


def is_incremental(call) -> bool:
    return call["fn"] == "cursor_page" and "updated_at_gte" in call["params"]


def stop_at(facts, when) -> None:
    """Let the call that matches be the last one the cycle budget allows."""
    def before(call):
        if when(call):
            facts.clock.t += 1000

    facts.airflow.before_call = before


def run_ids(facts, dag_id=None) -> list[str]:
    return [r["run_id"] for r in facts.db.rows(AirflowDagRunFact) if dag_id in (None, r["dag_id"])]


def seed_dag(airflow, dag_id, runs=("r1", "r2"), state="success"):
    for n, run_id in enumerate(runs):
        start = at(hours=-3 - n)
        airflow.add_run(dag_id, run_id, start=start, end=start + timedelta(minutes=10), state=state)
        airflow.add_ti(dag_id, run_id, "load", start=start, end=start + timedelta(minutes=5), duration=300.0)


def test_first_start_loads_the_newest_day_first(facts):
    a = facts.airflow
    a.add_run("etl", "today", start=at(hours=-2), end=at(hours=-1))
    a.add_run("etl", "old", start=at(days=-20), end=at(days=-20, hours=1))
    a.add_ti("etl", "today", "load", start=at(hours=-2), duration=5.0)
    a.add_ti("etl", "old", "load", start=at(days=-20), duration=5.0)
    stop_at(facts, lambda c: c["path"] == TASKS and c["params"].get("start_date_lt") == at(days=-1).isoformat())

    status = facts.sync(NOW)

    assert status.backlog is True
    incremental = [c for c in a.calls if is_incremental(c)]
    assert [c["params"] for c in incremental] == [{"updated_at_gte": at(seconds=-300).isoformat(), "order_by": "id"}] * 2
    history = [c for c in a.cursor_calls(RUNS) if is_history(c)]
    assert history[0]["params"] == {"start_date_gte": at(days=-1).isoformat(), "start_date_lt": NOW.isoformat(),
                                    "order_by": "id"}
    assert len(history) == 35 and history[-1]["params"]["start_date_gte"] == at(days=-35).isoformat()
    assert facts.db.state("airflow_dag_runs_history").initial_done is True
    tasks = facts.db.state("airflow_task_instances_history")
    assert (tasks.initial_done, tasks.slice_index, tasks.loaded_from) == (False, 1, at(days=-1))
    metrics = facts.metrics(NOW)
    assert metrics.not_ready_reason is None and metrics.lag_reason is None
    assert "task_runs_24h" in metrics.families and "queue_wait_seconds_24h" in metrics.families
    assert "dag_runs" in metrics.families and "dag_info" in metrics.families
    assert "task_runs_month" not in metrics.families and "task_daily_duration_seconds" not in metrics.families

    a.before_call = None
    status = facts.sync(at(seconds=5))

    assert status.backlog is False
    tasks = facts.db.state("airflow_task_instances_history")
    assert tasks.initial_done is True and tasks.pass_started_at is None and tasks.last_success_at == at(seconds=5)
    assert tasks.loaded_from == at(days=-35)
    assert len(facts.db.rows(AirflowTaskInstanceFact)) == 2
    families = facts.metrics(at(seconds=5)).families
    assert len(families) == 18 and families["task_runs_month"] == [(["etl", "success"], 2)]


def test_nothing_is_published_as_ready_before_the_run_history_is_loaded(facts):
    stop_at(facts, lambda c: c["path"] == RUNS and c["params"].get("start_date_lt") == at(days=-3).isoformat())
    assert facts.sync(NOW).backlog is True
    metrics = facts.metrics(NOW)
    assert metrics.not_ready_reason and set(metrics.families) == {"dag_info", "import_errors"}
    assert not any(c["path"] == TASKS and is_history(c) for c in facts.airflow.calls)


def test_budget_exhausted_mid_slice_resumes_from_the_stored_cursor(facts):
    a = facts.airflow
    a.page_size = 2
    for n in range(5):
        a.add_run("etl", f"r{n}", start=at(days=-3, hours=-1 - n), end=at(days=-3))
    slice_3 = lambda c: is_history(c) and c["path"] == RUNS and c["params"]["start_date_lt"] == at(days=-3).isoformat()  # noqa: E731
    stop_at(facts, lambda c: slice_3(c) and c["cursor"] != "")

    assert facts.sync(NOW).backlog is True
    state = facts.db.state("airflow_dag_runs_history")
    assert state.slice_index == 3 and state.pass_cursor and state.pass_started_at == NOW
    assert len(run_ids(facts)) == 4
    stored_cursor = state.pass_cursor

    a.before_call = None
    first = len(a.calls)
    assert facts.sync(at(minutes=2)).backlog is False
    resumed = [c for c in a.calls[first:] if is_history(c) and c["path"] == RUNS]
    assert resumed[0]["cursor"] == stored_cursor and resumed[0]["params"]["start_date_lt"] == at(days=-3).isoformat()
    pages = [c["cursor"] for c in a.calls if slice_3(c)]
    assert len(pages) == 3 and len(set(pages)) == 3
    assert len(run_ids(facts)) == 5
    assert facts.db.state("airflow_dag_runs_history").initial_done is True


def test_no_api_call_starts_after_the_deadline(facts):
    a = facts.airflow
    a.call_seconds = 10.0
    facts.sync(NOW)
    assert len(a.calls) == 5
    assert all(c["at"] < 1000.0 + airflow_sync.SYNC_BUDGET_SECONDS for c in a.calls)


def _loaded(facts, runs=5):
    a = facts.airflow
    a.add_dag("etl")
    facts.sync(NOW)
    a.page_size = 2
    return [a.add_run("etl", f"r{n}", start=at(seconds=30 + n), state="running", updated=at(seconds=60))
            for n in range(runs)]


def test_error_on_page_two_keeps_the_watermark_and_the_stored_page(facts):
    a = facts.airflow
    _loaded(facts)
    a.fail(lambda c: is_incremental(c) and c["path"] == RUNS and c["cursor"] != "", http_error(500))

    with pytest.raises(Exception, match="status 500"):
        facts.sync(at(seconds=120))
    state = facts.db.state("airflow_dag_runs")
    assert state.watermark == NOW and state.pass_started_at == at(seconds=120)
    assert state.pass_cursor and state.failures == 1
    assert len(run_ids(facts)) == 2

    facts.sync(at(seconds=240))
    state = facts.db.state("airflow_dag_runs")
    assert state.watermark == at(seconds=120) and state.pass_started_at is None and state.failures == 0
    assert state.last_success_at == at(seconds=240)
    assert len(run_ids(facts)) == 5


@pytest.mark.parametrize("status", [400, 422])
def test_rejected_cursor_restarts_the_pass_from_page_one(facts, status):
    a = facts.airflow
    _loaded(facts)
    a.fail(lambda c: is_incremental(c) and c["path"] == RUNS and c["cursor"] != "", http_error(status))

    with pytest.raises(Exception, match=f"status {status}"):
        facts.sync(at(seconds=120))
    state = facts.db.state("airflow_dag_runs")
    assert (state.pass_cursor, state.failures) == ("", 0)
    assert state.pass_started_at == at(seconds=120) and state.pass_lower_bound == at(seconds=-300)

    first = len(a.calls)
    facts.sync(at(seconds=240))
    again = [c for c in a.calls[first:] if is_incremental(c) and c["path"] == RUNS]
    assert again[0]["cursor"] == "" and again[0]["params"]["updated_at_gte"] == at(seconds=-300).isoformat()
    assert facts.db.state("airflow_dag_runs").watermark == at(seconds=120)
    assert len(run_ids(facts)) == 5


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_three_failures_on_a_stored_cursor_reset_it(facts, status):
    a = facts.airflow
    _loaded(facts)
    a.fail(lambda c: is_incremental(c) and c["path"] == RUNS and c["cursor"] != "", http_error(status), times=3)
    seen = []
    for n in range(3):
        with pytest.raises(Exception, match=f"status {status}"):
            facts.sync(at(seconds=120 * (n + 1)))
        state = facts.db.state("airflow_dag_runs")
        seen.append((bool(state.pass_cursor), state.failures))
        assert state.pass_started_at == at(seconds=120)
    assert seen == [(True, 1), (True, 2), (False, 0)]
    facts.sync(at(seconds=480))
    assert len(run_ids(facts)) == 5 and facts.db.state("airflow_dag_runs").watermark == at(seconds=120)


def test_history_cursor_failure_restarts_the_slice(facts):
    a = facts.airflow
    a.page_size = 2
    for n in range(5):
        a.add_run("etl", f"r{n}", start=at(hours=-1 - n))
    a.fail(lambda c: is_history(c) and c["path"] == RUNS and c["cursor"] != "", http_error(400))
    with pytest.raises(Exception, match="status 400"):
        facts.sync(NOW)
    state = facts.db.state("airflow_dag_runs_history")
    assert (state.slice_index, state.pass_cursor, state.pass_started_at) == (0, "", NOW)
    assert facts.sync(at(seconds=5)).backlog is False
    assert len(run_ids(facts)) == 5


def test_incremental_pass_reads_from_the_watermark_minus_the_overlap(facts):
    a = facts.airflow
    facts.sync(NOW)
    first = len(a.calls)
    facts.sync(at(seconds=120))
    calls = [c for c in a.calls[first:] if c["fn"] == "cursor_page"]
    assert [(c["path"], c["params"], c["cursor"]) for c in calls] == [
        (RUNS, {"updated_at_gte": at(seconds=-300).isoformat(), "order_by": "id"}, ""),
        (TASKS, {"updated_at_gte": at(seconds=-300).isoformat(), "order_by": "id"}, "")]
    facts.sync(at(seconds=240))
    assert a.calls[-1]["params"]["updated_at_gte"] == at(seconds=120 - 300).isoformat()


def test_running_run_becomes_success_in_one_row(facts):
    a = facts.airflow
    run = a.add_run("etl", "r1", start=at(minutes=-10), state="running")
    ti = a.add_ti("etl", "r1", "load", start=at(minutes=-9), state="running", try_number=1)
    facts.sync(NOW)
    assert [r["state"] for r in facts.db.rows(AirflowDagRunFact)] == ["running"]
    a.touch(run, at(seconds=60), state="success", end_date=at(seconds=50))
    a.touch(ti, at(seconds=60), state="success", end_date=at(seconds=40), duration=580.0, try_number=2)
    facts.sync(at(seconds=120))
    (row,) = facts.db.rows(AirflowDagRunFact)
    assert (row["state"], row["run_seconds"], store.utc(row["synced_at"])) == ("success", 650.0, at(seconds=120))
    (task,) = facts.db.rows(AirflowTaskInstanceFact)
    assert (task["state"], task["duration"], task["try_number"]) == ("success", 580.0, 2)


def test_rows_with_equal_updated_at_are_all_stored_once(facts):
    a = facts.airflow
    facts.sync(NOW)
    for n in range(250):
        a.add_run("etl", f"r{n:03d}", start=at(seconds=10), updated=at(seconds=60))
    first = len(a.calls)
    facts.sync(at(seconds=120))
    assert len([c for c in a.calls[first:] if is_incremental(c) and c["path"] == RUNS]) == 3
    assert run_ids(facts) == [f"r{n:03d}" for n in range(250)]


def test_row_updated_behind_the_cursor_is_read_by_the_next_pass(facts):
    a = facts.airflow
    runs = _loaded(facts)

    def update_first(call):
        if is_incremental(call) and call["path"] == RUNS and call["cursor"] != "" and runs[0]["state"] == "running":
            a.touch(runs[0], at(seconds=121), state="failed")

    a.before_call = update_first
    facts.sync(at(seconds=120))
    assert {r["run_id"]: r["state"] for r in facts.db.rows(AirflowDagRunFact)}["r0"] == "running"
    facts.sync(at(seconds=240))
    assert {r["run_id"]: r["state"] for r in facts.db.rows(AirflowDagRunFact)}["r0"] == "failed"


def test_row_updated_before_the_watermark_is_read_through_the_overlap(facts):
    a = facts.airflow
    facts.sync(NOW)
    a.add_run("etl", "late_commit", start=at(seconds=-250), updated=at(seconds=-200))
    facts.sync(at(seconds=120))
    assert run_ids(facts) == ["late_commit"]


def test_retention_deletes_old_rows_in_batches(facts, caplog):
    a = facts.airflow
    a.add_run("etl", "fresh", start=at(days=-34, hours=-23))
    facts.sync(NOW)
    old = at(days=-34, hours=-23, minutes=-50)
    rows = [{"dag_id": "etl", "run_id": f"old{n}", "state": "success", "start_date": old, "end_date": None,
             "run_seconds": None, "synced_at": NOW} for n in range(2500)]
    facts.db.run(lambda s: store.upsert_facts(s, AirflowDagRunFact, rows, changed_only=False))
    facts.db.statements.clear()
    with caplog.at_level(logging.INFO, logger="control_plane.platform_metrics"):
        facts.sync(at(minutes=30))
    assert run_ids(facts) == ["fresh"]
    deletes = [s for s, _n in facts.db.statements if s.startswith("DELETE") and "airflow_dag_run_fact" in s]
    assert len(deletes) == 2
    assert any(m.startswith("facts sync source=airflow expired=2500 seconds=") for m in caplog.messages)


def test_deleted_dag_loses_its_facts_after_two_listings_and_the_grace(facts):
    a = facts.airflow
    seed_dag(a, "old", state="failed")
    seed_dag(a, "keep")
    facts.sync(NOW)
    assert (["old", "failed"], 1) in facts.samples(NOW)["fast2dev_airflow_dag_last_run_state"]
    a.delete_dag("old")

    facts.sync(at(seconds=120))
    gone = facts.db.dag("old")
    assert (gone["missed_listings"], store.utc(gone["missing_since"])) == (1, at(seconds=120))
    assert len(run_ids(facts, "old")) == 2

    facts.sync(at(seconds=240))
    assert facts.db.dag("old")["missed_listings"] == 2 and len(run_ids(facts, "old")) == 2
    facts.sync(at(seconds=719))
    assert len(run_ids(facts, "old")) == 2
    assert (["old", "failed"], 1) in facts.samples(at(seconds=719))["fast2dev_airflow_dag_last_run_state"]

    facts.db.statements.clear()
    facts.sync(at(seconds=720))
    assert run_ids(facts, "old") == [] and facts.db.dag("old") is None
    assert not [t for t in facts.db.rows(AirflowTaskInstanceFact) if t["dag_id"] == "old"]
    assert len(run_ids(facts, "keep")) == 2 and facts.db.dag("keep")["missed_listings"] == 0
    deletes = [s.split(" WHERE")[0] for s, _n in facts.db.statements if s.startswith("DELETE")]
    assert [d.rsplit(".", 1)[-1] for d in deletes[:3]] == ["airflow_task_instance_fact", "airflow_dag_run_fact",
                                                           "airflow_dag"]
    samples = facts.samples(at(seconds=720))
    for name, rows in samples.items():
        assert not [labels for labels, _v in rows if labels and labels[0] == "old"], name
    assert samples["fast2dev_airflow_dag_last_run_state"] == [(["keep", "success"], 1)]


def test_interrupted_removal_continues_and_removes_the_dag_row_last(facts):
    a = facts.airflow
    seed_dag(a, "old")
    facts.sync(NOW)
    a.delete_dag("old")
    facts.sync(at(seconds=120))
    facts.clock.t = 5000.0
    stop_at(facts, lambda c: c["fn"] == "request")
    facts.sync(at(seconds=720))
    assert facts.db.dag("old") is not None and len(run_ids(facts, "old")) == 2
    a.before_call = None
    facts.sync(at(seconds=840))
    assert facts.db.dag("old") is None and run_ids(facts, "old") == []


def test_dag_skipped_by_one_listing_keeps_everything(facts):
    a = facts.airflow
    seed_dag(a, "etl")
    seed_dag(a, "other")
    facts.sync(NOW)
    a.listing = lambda: [dict(a.dags["other"])]
    facts.sync(at(seconds=700))
    assert facts.db.dag("etl")["missed_listings"] == 1 and len(run_ids(facts, "etl")) == 2
    assert (["etl", "false", "false"], 1) in facts.samples(at(seconds=700))["fast2dev_airflow_dag_info"]
    a.listing = None
    facts.sync(at(seconds=1400))
    row = facts.db.dag("etl")
    assert (row["missed_listings"], row["missing_since"], row["resync_pending"]) == (0, None, False)
    assert len(run_ids(facts, "etl")) == 2
    assert len([t for t in facts.db.rows(AirflowTaskInstanceFact) if t["dag_id"] == "etl"]) == 2


def _ghost(facts):
    a = facts.airflow
    a.add_dag("etl")
    facts.sync(NOW)
    a.listing = lambda: [dict(a.dags["etl"])]
    a.add_run("ghost", "r1", start=at(seconds=30), updated=at(seconds=60))
    facts.sync(at(seconds=120))
    row = facts.db.dag("ghost")
    assert (row["last_seen_at"], store.utc(row["missing_since"]), row["missed_listings"]) == (
        None, at(seconds=120), 0)
    assert "ghost" not in [labels[0] for labels, _v in facts.samples(at(seconds=120))["fast2dev_airflow_dag_info"]]
    return a


def test_unlisted_dag_with_facts_is_removed_only_after_the_grace(facts):
    _ghost(facts)
    facts.sync(at(seconds=240))
    facts.sync(at(seconds=360))
    row = facts.db.dag("ghost")
    assert (row["missed_listings"], store.utc(row["missing_since"])) == (2, at(seconds=120))
    assert run_ids(facts, "ghost") == ["r1"]
    facts.sync(at(seconds=720))
    assert run_ids(facts, "ghost") == [] and facts.db.dag("ghost") is None


def test_unlisted_dag_is_kept_when_the_next_listing_has_it(facts):
    a = _ghost(facts)
    a.listing = None
    facts.sync(at(seconds=240))
    row = facts.db.dag("ghost")
    assert (row["missing_since"], row["missed_listings"], row["resync_pending"]) == (None, 0, False)
    assert store.utc(row["last_seen_at"]) == at(seconds=240)
    facts.sync(at(days=1))
    assert run_ids(facts, "ghost") == ["r1"]


@pytest.mark.parametrize("broken", ["cut", "duplicate"])
def test_broken_dag_listing_stops_the_cycle_before_any_removal(facts, broken):
    a = facts.airflow
    seed_dag(a, "old")
    seed_dag(a, "keep")
    facts.sync(NOW)
    a.delete_dag("old")
    facts.sync(at(seconds=120))
    facts.sync(at(seconds=240))

    def listing():
        if broken == "cut":
            raise RuntimeError("/dags: read 1 items, total_entries is 2")
        return [dict(a.dags["keep"]), dict(a.dags["keep"])]

    a.listing = listing
    first = len(a.calls)
    with pytest.raises(RuntimeError, match="total_entries|more than once"):
        facts.sync(at(seconds=900))
    assert len(a.calls) == first + 1
    assert len(run_ids(facts, "old")) == 2 and facts.db.dag("old")["missed_listings"] == 2
    assert facts.db.state("airflow_dags").last_success_at == at(seconds=240)


def _recreated(facts):
    a = facts.airflow
    seed_dag(a, "etl", runs=("r1", "r2"))
    seed_dag(a, "other")
    facts.sync(NOW)
    survivor = [dict(r) for r in a.runs if (r["dag_id"], r["dag_run_id"]) == ("etl", "r2")][0]
    a.delete_dag("etl")
    facts.sync(at(seconds=120))
    assert facts.db.dag("etl")["missed_listings"] == 1
    a.add_dag("etl")
    a.runs.append(survivor)
    a.add_run("etl", "r3", start=at(seconds=130), state="running")
    return a


def test_dag_deleted_and_recreated_inside_the_grace_is_resynced(facts):
    a = _recreated(facts)
    first = len(a.calls)
    facts.sync(at(seconds=240))
    per_dag = [c for c in a.calls[first:] if c["path"] == "/dags/etl/dagRuns"]
    assert [(c["cursor"], c["params"]) for c in per_dag] == [
        ("", {"start_date_gte": at(seconds=240, days=-35).isoformat(), "order_by": "id"})]
    assert run_ids(facts, "etl") == ["r2", "r3"]
    assert [t["run_id"] for t in facts.db.rows(AirflowTaskInstanceFact) if t["dag_id"] == "etl"] == ["r2"]
    row = facts.db.dag("etl")
    assert (row["resync_pending"], row["missing_since"], row["missed_listings"]) == (False, None, 0)
    assert len(run_ids(facts, "other")) == 2
    assert not [c for c in a.calls if c["path"] == "/dags/other/dagRuns"]


def test_interrupted_resync_deletes_nothing_and_keeps_the_flag(facts):
    a = _recreated(facts)
    a.fail(lambda c: c["path"] == "/dags/etl/dagRuns", http_error(500))
    with pytest.raises(Exception, match="status 500"):
        facts.sync(at(seconds=240))
    assert run_ids(facts, "etl") == ["r1", "r2", "r3"]
    assert facts.db.dag("etl")["resync_pending"] is True
    facts.sync(at(seconds=360))
    assert run_ids(facts, "etl") == ["r2", "r3"] and facts.db.dag("etl")["resync_pending"] is False


def test_resync_stopped_by_the_deadline_keeps_the_flag(facts):
    a = _recreated(facts)
    stop_at(facts, lambda c: c["fn"] == "request")
    facts.sync(at(seconds=240))
    assert facts.db.dag("etl")["resync_pending"] is True and "r1" in run_ids(facts, "etl")
    assert not [c for c in a.calls if c["path"] == "/dags/etl/dagRuns"]


def test_resync_stopped_by_the_deadline_continues_from_the_stored_cursor(facts):
    a = _recreated(facts)
    for n in range(6):
        a.add_run("etl", f"x{n}", start=at(seconds=131 + n), state="running")
    a.page_size = 2
    name = airflow_sync.resync_state_name("etl")
    per_dag = lambda c: c["path"] == "/dags/etl/dagRuns"  # noqa: E731
    stop_at(facts, lambda c: per_dag(c) and c["cursor"] != "")

    facts.sync(at(seconds=240))
    state = facts.db.state(name)
    assert state.pass_started_at == at(seconds=240) and state.pass_cursor
    assert facts.db.dag("etl")["resync_pending"] is True and "r1" in run_ids(facts, "etl")
    assert len([c for c in a.calls if per_dag(c)]) == 2
    stored_cursor = state.pass_cursor

    a.before_call = None
    first = len(a.calls)
    facts.sync(at(seconds=360))
    resumed = [c for c in a.calls[first:] if per_dag(c)]
    assert resumed[0]["cursor"] == stored_cursor
    assert {c["params"]["start_date_gte"] for c in a.calls if per_dag(c)} == {at(seconds=240, days=-35).isoformat()}
    cursors = [c["cursor"] for c in a.calls if per_dag(c)]
    assert len(cursors) == 4 and len(set(cursors)) == 4
    assert run_ids(facts, "etl") == ["r2", "r3"] + [f"x{n}" for n in range(6)]
    assert facts.db.dag("etl")["resync_pending"] is False
    assert name not in [r["source"] for r in facts.db.rows(PlatformSyncState)]
    assert len(name) <= 64


def test_resync_older_than_an_hour_starts_again_from_page_one(facts):
    a = _recreated(facts)
    a.page_size = 1
    name = airflow_sync.resync_state_name("etl")
    per_dag = lambda c: c["path"] == "/dags/etl/dagRuns"  # noqa: E731
    stop_at(facts, per_dag)
    facts.sync(at(seconds=240))
    assert facts.db.state(name).pass_cursor
    a.before_call = None
    first = len(a.calls)
    later = at(seconds=240 + airflow_sync.RESYNC_MAX_SECONDS + 1)
    facts.sync(later)
    again = [c for c in a.calls[first:] if per_dag(c)]
    assert again[0]["cursor"] == "" and again[0]["params"]["start_date_gte"] == (later - timedelta(days=35)).isoformat()
    assert run_ids(facts, "etl") == ["r2", "r3"]


def test_removed_dag_takes_its_resync_progress_with_it(facts):
    a = _recreated(facts)
    a.page_size = 1
    name = airflow_sync.resync_state_name("etl")
    stop_at(facts, lambda c: c["path"] == "/dags/etl/dagRuns")
    facts.sync(at(seconds=240))
    assert facts.db.state(name).pass_cursor
    a.before_call = None
    a.delete_dag("etl")
    for seconds in (360, 480, 1080):
        facts.sync(at(seconds=seconds))
    assert facts.db.dag("etl") is None
    assert name not in [r["source"] for r in facts.db.rows(PlatformSyncState)]


def test_run_deleted_inside_a_living_dag_is_removed_by_the_next_history_pass(facts):
    a = facts.airflow
    seed_dag(a, "etl", runs=("r1", "r2"))
    facts.sync(NOW)
    a.delete_run("etl", "r1")
    facts.sync(at(seconds=120))
    assert run_ids(facts) == ["r1", "r2"]

    later = at(hours=24, minutes=1)
    a.add_run("etl", "brand_new", start=later - timedelta(minutes=1), state="running")

    def drop_before_history(call):
        if is_history(call) and call["path"] == RUNS and call["cursor"] == "":
            a.delete_run("etl", "brand_new")

    a.before_call = drop_before_history
    facts.sync(later)
    assert run_ids(facts) == ["brand_new", "r2"]
    assert [t["run_id"] for t in facts.db.rows(AirflowTaskInstanceFact)] == ["r2"]
    state = facts.db.state("airflow_dag_runs_history")
    assert state.last_success_at == later and state.pass_started_at is None


def test_count_check_requests_a_history_pass_after_two_checks_above_airflow(facts, caplog):
    a = facts.airflow
    seed_dag(a, "etl", runs=("r1", "r2"))
    with caplog.at_level(logging.INFO, logger="control_plane.platform_metrics"):
        facts.sync(NOW)
    assert "facts check source=airflow_dag_runs stored=2 airflow=2 requested=False" in caplog.messages
    state = facts.db.state("airflow_dag_runs_history")
    assert (state.checked_at, state.observed_total, state.requested) == (NOW, 0, False)
    a.delete_run("etl", "r1")

    facts.sync(at(seconds=1799))
    assert facts.db.state("airflow_dag_runs_history").checked_at == NOW
    facts.sync(at(seconds=1800))
    state = facts.db.state("airflow_dag_runs_history")
    assert (state.observed_total, state.requested) == (1, False)
    facts.sync(at(seconds=3600))
    state = facts.db.state("airflow_dag_runs_history")
    assert (state.observed_total, state.requested, state.pass_started_at) == (1, True, None)
    assert run_ids(facts) == ["r1", "r2"]

    facts.sync(at(seconds=3720))
    state = facts.db.state("airflow_dag_runs_history")
    assert (state.requested, state.last_success_at) == (False, at(seconds=3720))
    assert run_ids(facts) == ["r2"]
    tasks = facts.db.state("airflow_task_instances_history")
    assert (tasks.requested, tasks.last_success_at) == (False, at(seconds=3720))
    assert [t["run_id"] for t in facts.db.rows(AirflowTaskInstanceFact)] == ["r2"]


def test_count_check_leaves_out_dags_that_wait_for_removal(facts, caplog):
    a = facts.airflow
    seed_dag(a, "etl")
    seed_dag(a, "e2e_a", runs=("r1",))
    seed_dag(a, "e2e_b", runs=("r1",))
    facts.sync(NOW)
    a.delete_dag("e2e_a")
    with caplog.at_level(logging.INFO, logger="control_plane.platform_metrics"):
        facts.sync(at(seconds=1800))
    assert len(run_ids(facts, "e2e_a")) == 1
    assert "facts check source=airflow_dag_runs stored=3 airflow=3 requested=False" in caplog.messages
    assert "facts check source=airflow_task_instances stored=3 airflow=3 requested=False" in caplog.messages
    assert facts.db.state("airflow_dag_runs_history").observed_total == 0
    for seconds in (1920, 2400):
        facts.sync(at(seconds=seconds))
    assert facts.db.dag("e2e_a") is None

    a.delete_dag("e2e_b")
    first = len(a.calls)
    facts.sync(at(seconds=3600))
    assert len(run_ids(facts, "e2e_b")) == 1
    for source in ("airflow_dag_runs_history", "airflow_task_instances_history"):
        state = facts.db.state(source)
        assert (state.checked_at, state.observed_total, state.requested) == (at(seconds=3600), 0, False)
    facts.sync(at(seconds=3720))
    assert not [c for c in a.calls[first:] if is_history(c)]


def test_one_check_above_airflow_does_not_request_a_history_pass(facts):
    a = facts.airflow
    seed_dag(a, "etl", runs=("r1", "r2"))
    facts.sync(NOW)
    kept = [dict(r) for r in a.runs if r["dag_run_id"] == "r1"]
    a.runs = [r for r in a.runs if r["dag_run_id"] != "r1"]
    facts.sync(at(seconds=1800))
    assert facts.db.state("airflow_dag_runs_history").observed_total == 1
    a.runs += kept
    facts.sync(at(seconds=3600))
    state = facts.db.state("airflow_dag_runs_history")
    assert (state.observed_total, state.requested) == (0, False)
    a.runs = [r for r in a.runs if r["dag_run_id"] != "r1"]
    facts.sync(at(seconds=5400))
    assert facts.db.state("airflow_dag_runs_history").requested is False


def test_daily_pass_starts_after_24_hours_and_metrics_stay_ready(facts):
    a = facts.airflow
    seed_dag(a, "etl")
    facts.sync(NOW)
    first = len(a.calls)
    facts.sync(at(hours=24))
    assert not [c for c in a.calls[first:] if is_history(c)]

    later = at(hours=24, seconds=120)
    stop_at(facts, lambda c: is_history(c) and c["params"]["start_date_lt"] == (later - timedelta(days=2)).isoformat())
    status = facts.sync(later)
    state = facts.db.state("airflow_dag_runs_history")
    assert state.pass_started_at == later and state.initial_done is True and state.slice_index == 2
    assert state.loaded_from == at(days=-35)
    assert status.backlog is False
    metrics = facts.metrics(later)
    assert metrics.not_ready_reason is None and metrics.lag_reason is None and len(metrics.families) == 18


def test_lag_is_reported_when_an_incremental_pass_is_older_than_15_minutes(facts):
    a = facts.airflow
    assert facts.metrics(NOW).lag_reason == "airflow_dag_runs: no completed sync yet"
    facts.sync(NOW)
    assert facts.metrics(at(seconds=900)).lag_reason is None
    assert "airflow_dag_runs" in facts.metrics(at(seconds=901)).lag_reason
    a.fail(lambda c: is_incremental(c) and c["path"] == TASKS, http_error(503))
    with pytest.raises(Exception):
        facts.sync(at(seconds=901))
    assert "airflow_task_instances" in facts.metrics(at(seconds=901)).lag_reason


def test_stale_dag_keeps_its_facts_and_leaves_dag_info(facts):
    a = facts.airflow
    seed_dag(a, "etl")
    seed_dag(a, "removed_file")
    facts.sync(NOW)
    a.dags["removed_file"]["is_stale"] = True
    for seconds in (120, 240, 900):
        facts.sync(at(seconds=seconds))
    assert len(run_ids(facts, "removed_file")) == 2
    samples = facts.samples(at(seconds=900))
    assert samples["fast2dev_airflow_dag_info"] == [(["etl", "false", "false"], 1)]
    assert (["removed_file", "success"], 1) in samples["fast2dev_airflow_dag_last_run_state"]


def test_e2e_mark_is_kept_while_the_dag_is_out_of_the_listing(facts):
    a = facts.airflow
    a.add_dag("e2e_feature", tags=[{"name": "e2e"}, {"name": "review"}])
    seed_dag(a, "e2e_feature", state="failed")
    seed_dag(a, "keep")
    facts.sync(NOW)
    assert facts.db.dag("e2e_feature")["is_e2e"] is True and facts.db.dag("keep")["is_e2e"] is False
    a.listing = lambda: [dict(a.dags["keep"])]
    a.touch(a.runs[0], at(seconds=60), state="success")
    facts.sync(at(seconds=120))
    row = facts.db.dag("e2e_feature")
    assert (row["is_e2e"], row["missed_listings"]) == (True, 1)
    states = facts.samples(at(seconds=120))["fast2dev_airflow_dag_last_run_state"]
    assert sorted(states) == [([store.E2E_DAG_ID, "success"], 1), (["keep", "success"], 1)]
    a.listing = None
    a.dags["e2e_feature"]["tags"] = []
    facts.sync(at(seconds=240))
    assert facts.db.dag("e2e_feature")["is_e2e"] is False


def test_dag_flags_and_import_errors_come_from_the_listing(facts):
    a = facts.airflow
    a.add_dag("paused", is_paused=True)
    a.add_dag("broken", has_import_errors=True)
    a.import_errors = 4
    facts.sync(NOW)
    samples = facts.samples(NOW)
    assert samples["fast2dev_airflow_dag_info"] == [(["broken", "false", "true"], 1), (["paused", "true", "false"], 1)]
    assert samples["fast2dev_airflow_import_errors"] == [([], 4.0)]
    listing = [c for c in a.calls if c["fn"] == "list_all"][0]
    assert listing["params"] == {"exclude_stale": "false", "order_by": "dag_id"}


def test_no_session_is_open_during_api_calls_and_writes_use_short_transactions(facts):
    a = facts.airflow
    a.page_size = 2
    for n in range(7):
        a.add_run("etl", f"r{n}", start=at(hours=-1 - n))
    facts.sync(NOW)
    assert facts.db.open_sessions == 0
    assert {c["fn"] for c in a.calls} == {"list_all", "request", "cursor_page", "total"}
    assert facts.db.commits > len(a.cursor_calls())


def test_log_lines_carry_the_sync_fields(facts, caplog):
    a = facts.airflow
    seed_dag(a, "etl")
    a.add_run("etl", "x" * 300, start=at(hours=-1), updated=NOW)
    with caplog.at_level(logging.INFO, logger="control_plane.platform_metrics"):
        facts.sync(NOW)
        facts.metrics(NOW)
    text = "\n".join(caplog.messages)
    assert "facts sync source=airflow_dags listed=1 missing=0 removed_dags=0 removed_rows=0 resynced=0 seconds=" in text
    assert ("facts sync source=airflow_dag_runs kind=incremental calls=1 fetched=1 upserted=0 deleted=0 skipped=1 "
            f"complete=True slice=- loaded_from=- watermark={NOW.isoformat()} seconds=") in text
    assert ("facts sync source=airflow_dag_runs kind=history calls=35 fetched=3 upserted=2 deleted=0 skipped=1 "
            f"complete=True slice=- loaded_from={at(days=-35).isoformat()} watermark=- seconds=") in text
    assert "facts sync source=airflow_task_instances kind=history calls=35 fetched=2 upserted=2" in text
    assert "facts check source=airflow_task_instances stored=2 airflow=2 requested=False" in text
    assert "facts metrics source=airflow queries=19 seconds=" in text
