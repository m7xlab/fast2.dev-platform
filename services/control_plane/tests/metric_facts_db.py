"""Test harness for the stored metric facts: a database, a fake Airflow API and a clock.

The database is in-memory sqlite, or the PostgreSQL named by ``METRIC_FACTS_PG_URL`` (in a
temporary schema) when a test asks for it.
"""
from __future__ import annotations

import os
import asyncio
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import unquote

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models.metric_facts import (AirflowDag, AirflowDagRunFact, AirflowTaskInstanceFact, CicdWorkflowFact,
                                     PlatformSyncState)
from app.services import airflow_api, platform_metrics
from app.services.metric_facts import airflow_sync, store

MODELS = (AirflowDag, AirflowDagRunFact, AirflowTaskInstanceFact, CicdWorkflowFact, PlatformSyncState)
TABLES = [m.__table__ for m in MODELS]


def iso(ts: Optional[datetime]) -> Optional[str]:
    return ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if ts else None


def http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://airflow.test/api/v2")
    return httpx.HTTPStatusError(f"status {status}", request=request, response=httpx.Response(status, request=request))


class FakeClock:
    """Stands in for the ``time`` module of the sync module."""

    def __init__(self) -> None:
        self.t = 1000.0

    def monotonic(self) -> float:
        return self.t


class _AsyncSession:
    """The part of ``AsyncSession`` the store uses, on top of a sync session."""

    def __init__(self, db: "FactsDb") -> None:
        self._db = db
        self._session = Session(db.engine, expire_on_commit=False)

    async def __aenter__(self) -> "_AsyncSession":
        self._db.open_sessions += 1
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None:
            self._session.rollback()
        self._session.close()
        self._db.open_sessions -= 1

    async def run_sync(self, fn: Callable[..., Any], *args: Any) -> Any:
        return fn(self._session, *args)

    async def commit(self) -> None:
        self._session.commit()
        self._db.commits += 1

    async def rollback(self) -> None:
        self._session.rollback()


class FactsDb:
    def __init__(self, pg_url: Optional[str] = None) -> None:
        self._pg_schema = None
        if pg_url:
            self._pg_schema = f"metric_facts_test_{uuid.uuid4().hex[:12]}"
            self._base = sa.create_engine(pg_url)
            with self._base.begin() as conn:
                conn.execute(sa.text(f'CREATE SCHEMA "{self._pg_schema}"'))
        else:
            self._base = sa.create_engine("sqlite://", poolclass=StaticPool,
                                          connect_args={"check_same_thread": False})
        self.engine = self._base.execution_options(schema_translate_map={"control_plane": self._pg_schema})
        Base.metadata.create_all(self.engine, tables=TABLES)
        self.statements: list[tuple[str, int]] = []
        self.open_sessions = 0
        self.commits = 0
        sa.event.listen(self._base, "before_cursor_execute", self._record)

    def _record(self, conn, cursor, statement, parameters, context, executemany) -> None:
        self.statements.append((statement, len(parameters or ())))

    def open_session(self) -> _AsyncSession:
        return _AsyncSession(self)

    def session(self) -> Session:
        return Session(self.engine, expire_on_commit=False)

    def run(self, fn: Callable[..., Any], *args: Any) -> Any:
        return asyncio.run(store.run(fn, *args))

    def rows(self, model) -> list[dict[str, Any]]:
        table = model.__table__
        with self.session() as session:
            return [dict(r._mapping) for r in session.execute(sa.select(table).order_by(*table.primary_key.columns))]

    def state(self, source: str):
        with self.session() as session:
            return store.load_state(session, source)

    def dag(self, dag_id: str) -> Optional[dict[str, Any]]:
        return next((r for r in self.rows(AirflowDag) if r["dag_id"] == dag_id), None)

    def close(self) -> None:
        if self._pg_schema:
            with self._base.begin() as conn:
                conn.execute(sa.text(f'DROP SCHEMA "{self._pg_schema}" CASCADE'))
        self._base.dispose()


_RUNS = re.compile(r"^/dags/([^/]+)/dagRuns$")
_TASKS = re.compile(r"^/dags/([^/]+)/dagRuns/([^/]+)/taskInstances$")


class FakeAirflow:
    """In-memory Airflow API: DAGs, DAG runs and task instances with a hidden ``updated_at``."""

    def __init__(self, db: FactsDb, clock: FakeClock) -> None:
        self.db, self.clock = db, clock
        self.page_size = 100
        self.call_seconds = 0.0
        self.dags: dict[str, dict[str, Any]] = {}
        self.runs: list[dict[str, Any]] = []
        self.tis: list[dict[str, Any]] = []
        self.import_errors = 0
        self.calls: list[dict[str, Any]] = []
        self.listing: Optional[Callable[[], list[dict]]] = None
        self.before_call: Optional[Callable[[dict[str, Any]], None]] = None
        self._failures: list[list] = []
        self._ids = 0

    def _next_id(self) -> int:
        self._ids += 1
        return self._ids

    def add_dag(self, dag_id: str, **fields: Any) -> None:
        self.dags[dag_id] = {"dag_id": dag_id, "is_paused": False, "has_import_errors": False, "is_stale": False,
                             **fields}

    def add_run(self, dag_id: str, run_id: str, *, start: Optional[datetime], end: Optional[datetime] = None,
                state: Optional[str] = "success", updated: Optional[datetime] = None) -> dict[str, Any]:
        self.dags.setdefault(dag_id, {"dag_id": dag_id, "is_paused": False, "has_import_errors": False,
                                      "is_stale": False})
        item = {"dag_id": dag_id, "dag_run_id": run_id, "state": state, "start_date": iso(start),
                "end_date": iso(end), "_id": self._next_id(), "_updated_at": updated or end or start}
        self.runs.append(item)
        return item

    def add_ti(self, dag_id: str, run_id: str, task_id: str, *, start: Optional[datetime],
               end: Optional[datetime] = None, state: Optional[str] = "success", map_index: int = -1,
               try_number: Optional[int] = 1, duration: Optional[float] = None,
               queued: Optional[datetime] = None, updated: Optional[datetime] = None) -> dict[str, Any]:
        self.dags.setdefault(dag_id, {"dag_id": dag_id, "is_paused": False, "has_import_errors": False,
                                      "is_stale": False})
        item = {"id": str(uuid.uuid4()), "dag_id": dag_id, "dag_run_id": run_id, "task_id": task_id,
                "map_index": map_index, "state": state, "try_number": try_number, "start_date": iso(start),
                "end_date": iso(end), "queued_when": iso(queued), "duration": duration,
                "_id": self._next_id(), "_updated_at": updated or end or start}
        self.tis.append(item)
        return item

    def touch(self, item: dict[str, Any], updated: datetime, **changes: Any) -> None:
        for name, value in changes.items():
            item[name] = iso(value) if isinstance(value, datetime) else value
        item["_updated_at"] = updated

    def delete_dag(self, dag_id: str) -> None:
        self.dags.pop(dag_id, None)
        self.runs = [r for r in self.runs if r["dag_id"] != dag_id]
        self.tis = [t for t in self.tis if t["dag_id"] != dag_id]

    def delete_run(self, dag_id: str, run_id: str) -> None:
        self.runs = [r for r in self.runs if (r["dag_id"], r["dag_run_id"]) != (dag_id, run_id)]
        self.tis = [t for t in self.tis if (t["dag_id"], t["dag_run_id"]) != (dag_id, run_id)]

    def fail(self, when: Callable[[dict[str, Any]], bool], exc: Exception, times: int = 1) -> None:
        self._failures.append([when, exc, times])

    def public(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in item.items() if not k.startswith("_")} for item in items]

    def cursor_calls(self, path: Optional[str] = None) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["fn"] == "cursor_page" and (path is None or c["path"] == path)]

    def _enter(self, fn: str, path: str, params: dict[str, Any], cursor: Optional[str] = None) -> None:
        assert self.db.open_sessions == 0, "a database session is open during an API call"
        call = {"fn": fn, "path": path, "params": dict(params), "cursor": cursor, "at": self.clock.t}
        self.calls.append(call)
        self.clock.t += self.call_seconds
        if self.before_call:
            self.before_call(call)
        for failure in self._failures:
            if failure[2] > 0 and failure[0](call):
                failure[2] -= 1
                raise failure[1]

    def _select(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        runs, tasks = _RUNS.match(path), _TASKS.match(path)
        if runs:
            items, dag = self.runs, unquote(runs.group(1))
        elif tasks:
            items, dag = self.tis, unquote(tasks.group(1))
        else:
            raise AssertionError(f"unexpected path {path}")

        def ts(name: str) -> Optional[datetime]:
            return datetime.fromisoformat(params[name]) if params.get(name) else None

        lower, upper, updated = ts("start_date_gte"), ts("start_date_lt"), ts("updated_at_gte")
        out = []
        for item in items:
            start = platform_metrics._parse_ts(item["start_date"])
            if dag != "~" and item["dag_id"] != dag:
                continue
            if (lower or upper) and start is None:
                continue
            if lower and start < lower or upper and start >= upper:
                continue
            if updated and (item["_updated_at"] is None or item["_updated_at"] < updated):
                continue
            out.append(item)
        return sorted(out, key=lambda i: i["_id"])

    async def cursor_page(self, path: str, key: str, *, params: dict, cursor: str, page_size: int = 100,
                          timeout: float = 15.0) -> tuple[list[dict], Optional[str]]:
        self._enter("cursor_page", path, params, cursor)
        assert params.get("order_by") == "id"
        after = int(cursor[1:]) if cursor else 0
        rest = [i for i in self._select(path, params) if i["_id"] > after]
        page = rest[:self.page_size]
        following = f"c{page[-1]['_id']}" if len(rest) > len(page) else None
        return self.public(page), following

    async def list_all(self, path: str, key: str, *, params: Optional[dict] = None, page_size: int = 100,
                       timeout: float = 15.0) -> list[dict]:
        self._enter("list_all", path, params or {})
        assert path == "/dags" and (params or {}).get("exclude_stale") == "false"
        if self.listing:
            return self.listing()
        return [dict(self.dags[d]) for d in sorted(self.dags)]

    async def total(self, path: str, *, params: dict, timeout: float = 15.0) -> int:
        self._enter("total", path, params)
        return len(self._select(path, params))

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self._enter("request", path, kwargs.get("params") or {})
        assert path == "/importErrors"
        return {"total_entries": self.import_errors}


class Facts:
    """Database, fake Airflow and clock wired into the sync and store modules."""

    def __init__(self, db: FactsDb, clock: FakeClock, airflow: FakeAirflow) -> None:
        self.db, self.clock, self.airflow = db, clock, airflow

    def sync(self, now: datetime) -> airflow_sync.SyncStatus:
        return asyncio.run(airflow_sync.sync(now))

    def metrics(self, now: datetime) -> store.AirflowMetrics:
        return self.db.run(store.airflow_metrics, now, platform_metrics._tz())

    def samples(self, now: datetime) -> dict[str, list]:
        return {name: rows for name, _doc, _labels, rows
                in platform_metrics._airflow_samples(self.metrics(now).families)}


def install(monkeypatch, db: FactsDb) -> Facts:
    clock = FakeClock()
    airflow = FakeAirflow(db, clock)
    monkeypatch.setattr(store, "open_session", db.open_session)
    monkeypatch.setattr(airflow_sync, "time", clock)
    for name in ("cursor_page", "list_all", "total", "request"):
        monkeypatch.setattr(airflow_api, name, getattr(airflow, name))
    return Facts(db, clock, airflow)


@pytest.fixture
def facts(monkeypatch):
    db = FactsDb(os.getenv("METRIC_FACTS_PG_URL"))
    try:
        yield install(monkeypatch, db)
    finally:
        db.close()


def seed_random(airflow: FakeAirflow, now: datetime, seed: int = 7) -> None:
    """A mixed history: NULL states, odd try numbers, mapped tasks, runs across window and day edges."""
    import random
    from datetime import timedelta

    rng = random.Random(seed)
    tz = platform_metrics._tz()
    local = now.astimezone(tz)
    midnight = datetime(local.year, local.month, local.day, tzinfo=tz).astimezone(timezone.utc)
    month_start = datetime(local.year, local.month, 1, tzinfo=tz).astimezone(timezone.utc)
    edges = [midnight, month_start, now - timedelta(days=1), now - timedelta(days=7), now - timedelta(days=14),
             now - timedelta(hours=24), now - timedelta(days=31), now - timedelta(days=35)]
    airflow.add_dag("etl_sales")
    airflow.add_dag("etl_paused", is_paused=True)
    airflow.add_dag("etl_broken", has_import_errors=True)
    airflow.add_dag("etl_stale", is_stale=True)
    airflow.add_dag("e2e_branch_1", tags=[{"name": "e2e"}])
    airflow.import_errors = 3
    states = ["success", "success", "failed", "running", "queued", None]
    for dag_id in list(airflow.dags):
        starts = [now - timedelta(seconds=rng.uniform(60, 36 * 86400)) for _ in range(45)]
        starts += [edge + timedelta(seconds=offset) for edge in edges for offset in (-300.5, 240.25)]
        starts = [s for s in starts if s < now]
        for n, start in enumerate(starts):
            run_id = f"run_{n}"
            kind = rng.random()
            if kind < 0.15:
                end = None
            elif kind < 0.25:
                end = start - timedelta(seconds=5)
            elif kind < 0.35:
                end = start
            else:
                end = start + timedelta(seconds=rng.uniform(1, 7200))
            airflow.add_run(dag_id, run_id, start=start, end=end, state=rng.choice(states))
            for task_id in ("extract", "load"):
                for map_index in ((-1,) if task_id == "extract" else (0, 1)):
                    ti_start = start + timedelta(seconds=rng.uniform(0, 600))
                    queued = rng.choice([None, ti_start - timedelta(seconds=rng.uniform(0, 90)),
                                         ti_start + timedelta(seconds=5)])
                    airflow.add_ti(dag_id, run_id, task_id, map_index=map_index, start=ti_start,
                                   end=ti_start + timedelta(seconds=30), state=rng.choice(states),
                                   try_number=rng.choice([None, 0, 1, 1, 2, 3]),
                                   duration=rng.choice([None, 0.0, rng.uniform(0.5, 900)]), queued=queued)
        airflow.add_run(dag_id, "run_not_started", start=None, state="queued", updated=now)
        airflow.add_ti(dag_id, "run_not_started", "extract", start=None, state=None, try_number=0, updated=now)


def assert_parity(facts: Facts, now: datetime, *, allow_empty: tuple[str, ...] = ()) -> None:
    """The store output equals the reference algorithm run on the fake API's full lists."""
    import reference_metrics

    airflow = facts.airflow
    listed = [d for _id, d in sorted(airflow.dags.items()) if not d.get("is_stale")]
    expected = reference_metrics.airflow_samples(listed, airflow.import_errors, airflow.public(airflow.runs),
                                                 airflow.public(airflow.tis), now)
    actual = facts.samples(now)
    assert set(actual) == set(expected) and len(expected) == 16
    for name, rows in expected.items():
        want = {tuple(labels): value for labels, value in rows}
        got = {tuple(labels): value for labels, value in actual[name]}
        assert len(got) == len(actual[name]), f"{name}: duplicate label sets"
        assert set(got) == set(want), f"{name}: label sets differ"
        assert rows or name in allow_empty, f"{name}: the fixture produced no rows"
        for labels, value in want.items():
            assert got[labels] == pytest.approx(value, rel=1e-9, abs=1e-6), f"{name}{labels}"
