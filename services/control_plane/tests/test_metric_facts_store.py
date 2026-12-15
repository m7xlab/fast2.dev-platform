import asyncio
import importlib.util
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import asyncpg

from app.models.metric_facts import AirflowDagRunFact, AirflowTaskInstanceFact
from app.services.metric_facts import airflow_sync, store
from metric_facts_db import MODELS, FactsDb, assert_parity, facts, install, iso, seed_random  # noqa: F401

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def _run(n: int, **fields):
    return {"dag_id": "etl", "dag_run_id": f"r{n}", "state": "success", "start_date": iso(NOW - timedelta(hours=2)),
            "end_date": iso(NOW - timedelta(hours=1)), **fields}


def _ti(n: int, **fields):
    return {"dag_id": "etl", "dag_run_id": "r1", "task_id": f"t{n}", "map_index": -1, "state": "success",
            "try_number": 1, "start_date": iso(NOW - timedelta(hours=2)), "end_date": iso(NOW - timedelta(hours=1)),
            "queued_when": iso(NOW - timedelta(hours=2, seconds=30)), "duration": 3600.0, **fields}


def _write(db, model, items, now, *, changed_only):
    prepared = store.prepare(model, items, now)
    db.run(lambda session: store.write_page(session, model, prepared, now, changed_only=changed_only))
    return prepared


def _statements():
    since = NOW - timedelta(days=35)
    buckets = store.buckets_between(since, NOW, timezone.utc)
    tasks = AirflowTaskInstanceFact.__table__
    return {
        "q1": store.q_runs_per_day(store.DAG_RUNS, since, buckets),
        "q2": store.q_run_seconds_per_day(store.DAG_RUNS, since, buckets),
        "q3": store.q_period_runs(store.DAG_RUNS, since, NOW - timedelta(hours=12), NOW),
        "q4": store.q_last_runs(store.DAG_RUNS, since),
        "q4_e2e": store.q_last_runs(store.E2E_BRANCH_RUNS, since),
        "q5": store.q_last_success(since),
        "q6": store.q_tasks_24h(NOW - timedelta(hours=24)),
        "q7": store.q_queue_wait(NOW - timedelta(hours=24)),
        "q8": store.q_tasks_month(since),
        "q9": store.q_task_daily(since, buckets),
        "dag_info": store.q_dag_info(),
        "late_runs": store.q_late_runs(store.DAG_RUNS, buckets[-1][2]),
        "late_tasks": store.q_late_tasks(buckets[-1][2]),
        "count_since": store.q_count_since(AirflowTaskInstanceFact, since),
        "delete_batch": store.delete_batch_stmt(AirflowTaskInstanceFact, tasks.c.start_date < since),
    }


@pytest.mark.parametrize("name", sorted(_statements()))
def test_statements_compile_for_asyncpg(name):
    compiled = _statements()[name].compile(dialect=asyncpg.dialect())
    sql = str(compiled)
    group_by = sql.split("GROUP BY")[1:]
    assert all("$" not in part.split(") AS ")[0].split("ORDER BY")[0] for part in group_by[-1:]), sql
    for position, param in enumerate(compiled.positiontup, start=1):
        if isinstance(compiled.params[param], str):
            assert f"CAST(${position}::VARCHAR AS VARCHAR)" in sql, f"{name}: ${position} is not cast"


def test_grouped_statements_group_by_plain_columns_only():
    for name in ("q1", "q2", "q3", "q6", "q8", "q9"):
        sql = str(_statements()[name].compile(dialect=asyncpg.dialect()))
        outer = sql.rsplit("GROUP BY", 1)[1]
        assert re.fullmatch(r"\s*x\.\w+(, x\.\w+)*\s*", outer), f"{name}: {outer}"
        assert "CAST(" in sql


def test_upsert_writes_one_row_per_key_in_chunks(facts):
    db = facts.db
    items = [_ti(n % 1201, duration=float(n)) for n in range(1500)]
    prepared = _write(db, AirflowTaskInstanceFact, items, NOW, changed_only=True)
    assert len(prepared.rows) == 1201
    rows = db.rows(AirflowTaskInstanceFact)
    assert len(rows) == 1201
    by_task = {r["task_id"]: r["duration"] for r in rows}
    assert by_task["t0"] == 1201.0 and by_task["t1200"] == 1200.0
    columns = len(AirflowTaskInstanceFact.__table__.columns)
    inserts = [n for sql, n in db.statements if sql.startswith("INSERT") and "airflow_task_instance_fact (" in sql]
    assert [n // columns for n in inserts] == [500, 500, 201]
    assert max(n for _sql, n in db.statements) <= 32_767


def test_one_statement_never_holds_a_key_twice(facts):
    rows = [store.prepare(AirflowDagRunFact, [_run(1, state=s)], NOW).rows[("etl", "r1")] for s in ("a", "b")]
    facts.db.run(lambda session: store.upsert_facts(session, AirflowDagRunFact, rows, changed_only=False))
    assert [r["state"] for r in facts.db.rows(AirflowDagRunFact)] == ["b"]


def test_batched_delete_commits_every_batch(facts):
    db = facts.db
    old = NOW - timedelta(days=40)
    rows = [{"dag_id": "etl", "run_id": f"r{n}", "state": "success", "start_date": old, "end_date": None,
             "run_seconds": None, "synced_at": old} for n in range(5000)]
    db.run(lambda session: store.upsert_facts(session, AirflowDagRunFact, rows, changed_only=False))
    db.statements.clear()
    commits = db.commits
    cycle = airflow_sync._Cycle(NOW, facts.clock.t + 45)
    table = AirflowDagRunFact.__table__
    deleted, done = asyncio.run(airflow_sync._delete_all(cycle, AirflowDagRunFact, table.c.start_date < NOW))
    assert (deleted, done) == (5000, True)
    assert len([s for s, _n in db.statements if s.startswith("DELETE")]) == 3
    assert db.commits - commits == 3
    assert db.rows(AirflowDagRunFact) == []


def test_batched_delete_stops_at_the_deadline(facts):
    db = facts.db
    old = NOW - timedelta(days=40)
    rows = [{"dag_id": "etl", "run_id": f"r{n}", "state": None, "start_date": old, "end_date": None,
             "run_seconds": None, "synced_at": old} for n in range(2500)]
    db.run(lambda session: store.upsert_facts(session, AirflowDagRunFact, rows, changed_only=False))
    cycle = airflow_sync._Cycle(NOW, facts.clock.t)
    table = AirflowDagRunFact.__table__
    assert asyncio.run(airflow_sync._delete_all(cycle, AirflowDagRunFact, table.c.start_date < NOW)) == (0, False)
    assert len(db.rows(AirflowDagRunFact)) == 2500


def test_incremental_upsert_leaves_unchanged_rows_and_history_upsert_stamps(facts):
    db = facts.db
    later, latest = NOW + timedelta(minutes=2), NOW + timedelta(minutes=4)
    _write(db, AirflowDagRunFact, [_run(1), _run(2, state="running", end_date=None)], NOW, changed_only=True)
    _write(db, AirflowDagRunFact, [_run(1), _run(2)], later, changed_only=True)
    rows = {r["run_id"]: r for r in db.rows(AirflowDagRunFact)}
    assert store.utc(rows["r1"]["synced_at"]) == NOW
    assert store.utc(rows["r2"]["synced_at"]) == later
    assert rows["r2"]["state"] == "success" and rows["r2"]["run_seconds"] == 3600.0
    _write(db, AirflowDagRunFact, [_run(1), _run(2)], latest, changed_only=False)
    assert {store.utc(r["synced_at"]) for r in db.rows(AirflowDagRunFact)} == {latest}


def test_row_rules(facts):
    items = [_ti(1, map_index=None, try_number=None, duration=None, queued_when=None, state=""),
             _ti(2, queued_when=iso(NOW - timedelta(hours=1)), end_date=iso(NOW - timedelta(hours=3)), duration=7)]
    _write(facts.db, AirflowTaskInstanceFact, items, NOW, changed_only=True)
    first, second = facts.db.rows(AirflowTaskInstanceFact)
    assert (first["map_index"], first["state"], first["try_number"], first["duration"]) == (-1, None, None, None)
    assert first["queue_wait_seconds"] is None
    assert second["queue_wait_seconds"] is None and second["duration"] == 7.0
    _write(facts.db, AirflowDagRunFact, [_run(1, end_date=iso(NOW - timedelta(hours=3)))], NOW, changed_only=True)
    assert facts.db.rows(AirflowDagRunFact)[0]["run_seconds"] is None


@pytest.mark.parametrize("start", [None, NOW - timedelta(days=35, seconds=1)])
def test_out_of_window_item_is_not_stored_and_removes_the_stored_row(facts, start):
    db = facts.db
    _write(db, AirflowDagRunFact, [_run(1), _run(2)], NOW, changed_only=True)
    prepared = _write(db, AirflowDagRunFact, [_run(1, start_date=iso(start)), _run(3, start_date=iso(start))], NOW,
                      changed_only=True)
    assert prepared.rows == {} and prepared.drop == {("etl", "r1"), ("etl", "r3")}
    assert [r["run_id"] for r in db.rows(AirflowDagRunFact)] == ["r2"]


def test_last_item_wins_between_in_window_and_out_of_window(facts):
    prepared = store.prepare(AirflowDagRunFact, [_run(1, start_date=None), _run(1)], NOW)
    assert list(prepared.rows) == [("etl", "r1")] and prepared.drop == set()
    prepared = store.prepare(AirflowDagRunFact, [_run(1), _run(1, start_date=None)], NOW)
    assert prepared.rows == {} and prepared.drop == {("etl", "r1")}


def test_over_long_or_missing_key_is_skipped_and_counted(facts):
    items = [_run(1), _run(2, dag_run_id="x" * 251), _run(3, dag_id="d" * 251), _run(4, state="s" * 51),
             _run(5, dag_run_id=None)]
    prepared = _write(facts.db, AirflowDagRunFact, items, NOW, changed_only=True)
    assert prepared.skipped == 4
    assert [r["run_id"] for r in facts.db.rows(AirflowDagRunFact)] == ["r1"]
    assert [d["dag_id"] for d in facts.db.rows(MODELS[0])] == ["etl"]


def test_state_round_trip_returns_utc_timestamps(facts):
    vilnius = timezone(timedelta(hours=2))
    facts.db.run(lambda s: store.save_state(s, "x", watermark=datetime(2026, 11, 28, 14, 0, tzinfo=vilnius),
                                           pass_cursor="c1"))
    state = facts.db.state("x")
    assert state.watermark == NOW and state.watermark.tzinfo == timezone.utc
    assert (state.pass_cursor, state.initial_done, state.failures, state.requested) == ("c1", False, 0, False)
    assert facts.db.state("never").watermark is None and facts.db.state("never").initial_done is False


def test_migration_and_models_have_the_same_columns():
    def load(name):
        path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / f"{name}.py"
        spec = importlib.util.spec_from_file_location(f"migration_{name[:4]}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    m23, m24 = load("0023_metric_facts"), load("0024_airflow_dag_is_e2e")
    m25, m27 = load("0025_first_terminal_state"), load("0027_dag_long_running")
    assert m23.revision == "0023_metric_facts"
    assert m23.down_revision == "0022_f2dq_table_samples_switch"
    assert m24.revision == "0024_airflow_dag_is_e2e"
    assert m24.down_revision == "0023_metric_facts"
    assert m25.revision == "0025_first_terminal_state"
    assert m25.down_revision == "0024_airflow_dag_is_e2e"
    assert len(m25.revision) <= 32  # must fit alembic_version.version_num varchar(32)
    assert m27.down_revision == "0026_f2dc_erd_enabled" and len(m27.revision) <= 32

    class Recorder:
        def __init__(self):
            self.tables, self.indexes, self.dropped, self.dropped_columns = {}, {}, [], []

        def create_table(self, name, *items, schema=None):
            assert schema == "control_plane"
            table = sa.Table(name, sa.MetaData(), *items)
            self.tables[name] = ({c.name: c for c in table.columns}, [c.name for c in table.primary_key.columns])

        def create_index(self, name, table, columns, schema=None):
            assert schema == "control_plane"
            self.indexes[name] = (table, columns)

        def add_column(self, table, column, schema=None):
            assert schema == "control_plane"
            self.tables[table][0][column.name] = column

        def drop_column(self, table, name, schema=None):
            assert schema == "control_plane"
            self.dropped_columns.append((table, name))

        def drop_index(self, name, table_name=None, schema=None):
            self.dropped.append(name)

        def drop_table(self, name, schema=None):
            self.dropped.append(name)

        def execute(self, *args, **kwargs):
            pass

    op = Recorder()
    m23.op = m24.op = m25.op = m27.op = op
    m23.upgrade()
    m24.upgrade()
    m25.upgrade()
    m27.upgrade()
    assert set(op.tables) == {m.__tablename__ for m in MODELS}
    for model in MODELS:
        table = model.__table__
        columns, keys = op.tables[table.name]
        assert list(columns) == [c.name for c in table.columns]
        assert keys == [c.name for c in table.primary_key.columns]
        for column in table.columns:
            migrated = columns[column.name]
            assert type(migrated.type) is type(column.type), column.name
            assert getattr(migrated.type, "length", None) == getattr(column.type, "length", None), column.name
            assert migrated.nullable == column.nullable, column.name
            assert (migrated.server_default is None) == (column.server_default is None), column.name
        for index in table.indexes:
            assert op.indexes[index.name] == (table.name, [c.name for c in index.columns])
    assert len(op.indexes) == sum(len(m.__table__.indexes) for m in MODELS)
    m24.downgrade()
    assert op.dropped_columns == [("airflow_dag", "is_e2e")] and op.dropped == []
    m23.downgrade()
    assert op.dropped == list(op.indexes)[::-1] + list(op.tables)[::-1]


def test_dag_rows_store_the_e2e_mark_from_the_listing_tags(facts):
    db = facts.db
    both = [{"name": "review"}, {"name": "e2e"}, {"name": "dbt"}]

    def listed(tags_by_dag, now):
        dags = [{"dag_id": dag_id, "tags": tags} for dag_id, tags in tags_by_dag.items()]
        db.run(lambda session: store.upsert_dags(session, dags, now))
        return {r["dag_id"]: r["is_e2e"] for r in db.rows(MODELS[0])}

    db.run(lambda session: store.ensure_dags(session, ["new"], NOW))
    assert db.dag("new")["is_e2e"] is False
    assert listed({"branch": both, "etl": [{"name": "e2e"}], "new": both}, NOW) == {
        "branch": True, "etl": False, "new": True}
    later = NOW + timedelta(minutes=2)
    assert listed({"branch": None, "etl": both, "new": both}, later) == {"branch": False, "etl": True, "new": True}
    db.run(lambda session: store.ensure_dags(session, ["etl", "unlisted"], later))
    assert (db.dag("etl")["is_e2e"], db.dag("unlisted")["is_e2e"]) == (True, False)


LAST_24H = ("fast2dev_airflow_task_runs_24h", "fast2dev_airflow_task_retried_24h",
            "fast2dev_airflow_task_duration_seconds_24h", "fast2dev_airflow_queue_wait_seconds_24h")


@pytest.mark.skipif(not os.getenv("METRIC_FACTS_PG_URL"), reason="METRIC_FACTS_PG_URL is not set")
@pytest.mark.parametrize("zone", ["UTC", "Europe/Vilnius", "Asia/Kolkata"])
def test_parity_on_postgresql(monkeypatch, zone):
    from app.config import settings

    monkeypatch.setattr(settings, "metrics_timezone", zone)
    now = datetime(2026, 12, 3, 10, 17, tzinfo=timezone.utc)
    db = FactsDb(os.environ["METRIC_FACTS_PG_URL"])
    try:
        pg = install(monkeypatch, db)
        seed_random(pg.airflow, now)
        assert pg.sync(now).backlog is False
        assert_parity(pg, now)
        pg.airflow.delete_dag("e2e_branch_1")
        pg.airflow.delete_run("etl_sales", "run_3")
        pg.sync(now + timedelta(minutes=2))
        pg.sync(now + timedelta(hours=25))
        assert_parity(pg, now + timedelta(hours=25), allow_empty=LAST_24H)
    finally:
        db.close()


def test_write_statements_compile_for_asyncpg():
    from types import SimpleNamespace

    class Capture:
        def __init__(self):
            self.statements = []

        def execute(self, statement):
            self.statements.append(str(statement.compile(dialect=asyncpg.dialect())))
            return SimpleNamespace(rowcount=0)

    session = Capture()
    prepared = store.prepare(AirflowTaskInstanceFact, [_ti(1), _ti(2)], NOW)
    store.upsert_facts(session, AirflowTaskInstanceFact, prepared.rows.values(), changed_only=True)
    store.upsert_facts(session, AirflowTaskInstanceFact, prepared.rows.values(), changed_only=False)
    store.delete_keys(session, AirflowTaskInstanceFact, [("etl", "r1", "t1", -1)])
    store.upsert_dags(session, [{"dag_id": "etl"}], NOW)
    store.mark_missing(session, NOW)
    store.ensure_dags(session, ["etl"], NOW)
    store.finish_resync(session, "etl", NOW)
    changed, always, keys, dags, missing, ensure = session.statements[:6]
    assert "ON CONFLICT (dag_id, run_id, task_id, map_index) DO UPDATE SET" in changed
    assert "synced_at = excluded.synced_at" in changed and "dag_id = excluded" not in changed
    for column in ("state", "try_number", "start_date", "end_date", "queued_when", "duration"):
        assert f"airflow_task_instance_fact.{column} IS DISTINCT FROM excluded.{column}" in changed
    assert "IS DISTINCT FROM" not in always and "DO UPDATE SET" in always
    assert "(control_plane.airflow_task_instance_fact.dag_id, control_plane.airflow_task_instance_fact.run_id" in keys
    assert ("resync_pending = (control_plane.airflow_dag.resync_pending OR "
            "control_plane.airflow_dag.missing_since IS NOT NULL AND "
            "control_plane.airflow_dag.last_seen_at IS NOT NULL)") in dags
    assert "missing_since = NULL" in dags and "missed_listings = " in dags
    assert "is_e2e = excluded.is_e2e" in dags
    assert "missing_since=coalesce(control_plane.airflow_dag.missing_since, " in missing
    assert "ON CONFLICT (dag_id) DO NOTHING" in ensure
    assert "NOT IN (SELECT control_plane.airflow_dag_run_fact.run_id" in session.statements[7]
