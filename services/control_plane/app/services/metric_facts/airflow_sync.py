"""Keeps the stored Airflow facts current.

One cycle lists the DAGs, reads what changed since the last pass, removes DAGs that are gone,
resyncs DAGs that came back, loads or repairs history one day at a time, expires old rows and
compares row counts with Airflow. Every step stops at the cycle budget and continues next cycle.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.models.metric_facts import AirflowDagRunFact, AirflowTaskInstanceFact
from app.services import airflow_api
from app.services import platform_metrics as pm
from app.services.metric_facts import store

OVERLAP_SECONDS = 300
SYNC_BUDGET_SECONDS = 45
SYNC_HARD_CAP_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 15
GONE_GRACE_SECONDS = 600
GONE_MIN_MISSED_LISTINGS = 2
RETENTION_DAYS = store.RETENTION_DAYS
SLICE_SECONDS = 86400
RECONCILE_INTERVAL_SECONDS = 86400
RECONCILE_MIN_GAP_SECONDS = 3600
DRIFT_CHECK_SECONDS = 1800
STALE_AFTER_SECONDS = store.STALE_AFTER_SECONDS
CURSOR_MAX_FAILURES = 3
UPSERT_CHUNK = store.UPSERT_CHUNK
DELETE_BATCH = store.DELETE_BATCH
RESYNC_DAGS_PER_CYCLE = 20
RESYNC_MAX_SECONDS = 3600

logger = pm.logger


@dataclass
class SyncStatus:
    backlog: bool


@dataclass(frozen=True)
class Source:
    name: str
    path: str
    key: str
    model: Any

    @property
    def history(self) -> str:
        return f"{self.name}_history"


DAG_RUNS = Source("airflow_dag_runs", "/dags/~/dagRuns", "dag_runs", AirflowDagRunFact)
TASK_INSTANCES = Source("airflow_task_instances", "/dags/~/dagRuns/~/taskInstances", "task_instances",
                        AirflowTaskInstanceFact)
SOURCES = (DAG_RUNS, TASK_INSTANCES)


@dataclass
class _Cycle:
    now: datetime
    deadline: float

    def expired(self) -> bool:
        return time.monotonic() >= self.deadline


@dataclass
class _Counts:
    calls: int = 0
    fetched: int = 0
    upserted: int = 0
    deleted: int = 0
    skipped: int = 0
    complete: bool = False


def _show(value: Any) -> str:
    if value is None:
        return "-"
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _log_pass(source: Source, kind: str, counts: _Counts, state: Any, watermark: Any, started: float) -> None:
    logger.info(
        "facts sync source=%s kind=%s calls=%d fetched=%d upserted=%d deleted=%d skipped=%d complete=%s "
        "slice=%s loaded_from=%s watermark=%s seconds=%.2f",
        source.name, kind, counts.calls, counts.fetched, counts.upserted, counts.deleted, counts.skipped,
        counts.complete, _show(state.slice_index), _show(state.loaded_from), _show(watermark),
        time.monotonic() - started)


def _cursor_rejected(exc: Exception) -> bool:
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    code = exc.response.status_code
    return 400 <= code < 500 and code not in (401, 403, 429)


def _cursor_failed(session, state_name: str, rejected: bool) -> None:
    failures = 0 if rejected else store.load_state(session, state_name).failures + 1
    if rejected or failures >= CURSOR_MAX_FAILURES:
        store.save_state(session, state_name, pass_cursor="", failures=0)
    else:
        store.save_state(session, state_name, failures=failures)


async def _page(source: Source, state_name: str, params: dict, cursor: str) -> tuple[list[dict], Optional[str]]:
    """One page of a stored pass. A failure on a stored cursor is counted and may reset the cursor."""
    try:
        return await airflow_api.cursor_page(source.path, source.key, params=params, cursor=cursor,
                                             timeout=HTTP_TIMEOUT_SECONDS)
    except Exception as exc:
        if cursor:
            await store.run(_cursor_failed, state_name, _cursor_rejected(exc))
        raise


async def _list_dags(cycle: _Cycle) -> tuple[int, int]:
    """Step A: store the DAG listing and count a missed listing for every DAG it did not contain."""
    now = cycle.now
    dags = await airflow_api.list_all("/dags", "dags", params={"exclude_stale": "false", "order_by": "dag_id"},
                                      timeout=HTTP_TIMEOUT_SECONDS)
    ids = [d.get("dag_id") for d in dags]
    if len(set(ids)) != len(ids):
        raise RuntimeError("/dags: the listing holds a dag_id more than once")
    errors = await airflow_api.request("GET", "/importErrors", params={"limit": 1}, timeout=HTTP_TIMEOUT_SECONDS)

    def write(session) -> int:
        store.upsert_dags(session, dags, now)
        missing = store.mark_missing(session, now)
        store.save_state(session, "airflow_dags", observed_total=int(errors.get("total_entries") or 0),
                         last_success_at=now)
        return missing

    return len(dags), await store.run(write)


async def _incremental(cycle: _Cycle, source: Source) -> None:
    """Step B: read everything updated since the last pass started, minus the overlap."""
    now = cycle.now
    started = time.monotonic()
    counts = _Counts()

    def begin(session):
        state = store.load_state(session, source.name)
        if state.pass_started_at is not None:
            return state
        return store.save_state(session, source.name, pass_started_at=now, pass_cursor="",
                                pass_lower_bound=(state.watermark or now) - timedelta(seconds=OVERLAP_SECONDS))

    state = await store.run(begin)
    watermark = state.watermark
    params = {"updated_at_gte": state.pass_lower_bound.isoformat(), "order_by": "id"}
    cursor = state.pass_cursor or ""
    try:
        while not counts.complete and not cycle.expired():
            counts.calls += 1
            items, following = await _page(source, source.name, params, cursor)
            prepared = store.prepare(source.model, items, now)

            def write(session):
                written = store.write_page(session, source.model, prepared, now, changed_only=True)
                if following is None:
                    store.save_state(session, source.name, watermark=state.pass_started_at, pass_started_at=None,
                                     pass_lower_bound=None, pass_cursor=None, failures=0, last_success_at=now)
                else:
                    store.save_state(session, source.name, pass_cursor=following, failures=0)
                return written

            upserted, deleted = await store.run(write)
            counts.fetched += len(items)
            counts.upserted += upserted
            counts.deleted += deleted
            counts.skipped += prepared.skipped
            if following is None:
                counts.complete, watermark = True, state.pass_started_at
            else:
                cursor = following
    finally:
        _log_pass(source, "incremental", counts, state, watermark, started)


async def _delete_all(cycle: _Cycle, model, *conditions: Any) -> tuple[int, bool]:
    """Delete matching rows batch by batch. Returns the rows deleted and whether none are left."""
    deleted = 0
    while not cycle.expired():
        batch = await store.run(store.delete_batch, model, *conditions)
        deleted += batch
        if batch < DELETE_BATCH:
            return deleted, True
    return deleted, False


async def _remove_gone(cycle: _Cycle) -> tuple[int, int]:
    """Step C: delete the facts of DAGs that stayed out of the listing, then the DAG row."""
    gone = await store.run(store.gone_dags, cycle.now - timedelta(seconds=GONE_GRACE_SECONDS),
                           GONE_MIN_MISSED_LISTINGS)
    removed_dags = removed_rows = 0
    for dag_id in gone:
        for model in (AirflowTaskInstanceFact, AirflowDagRunFact):
            deleted, _done = await _delete_all(cycle, model, model.__table__.c.dag_id == dag_id)
            removed_rows += deleted
        if cycle.expired():
            break
        if await store.run(_forget_dag, dag_id):
            removed_dags += 1
    return removed_dags, removed_rows


def _forget_dag(session, dag_id: str) -> bool:
    if not store.delete_dag_if_empty(session, dag_id):
        return False
    store.delete_state(session, resync_state_name(dag_id))
    return True


def resync_state_name(dag_id: str) -> str:
    """Name of the sync state row that holds the resync progress of one DAG."""
    return f"airflow_resync_{hashlib.sha256(dag_id.encode()).hexdigest()[:40]}"


async def _resync_dag(cycle: _Cycle, dag_id: str) -> bool:
    """Reread the runs of one DAG from the stored cursor. False when the cycle budget ended first.

    The start time and the cursor are stored after every page, so the next cycle continues where
    this one stopped. A resync that is older than RESYNC_MAX_SECONDS starts again from page one.
    """
    now = cycle.now
    name = resync_state_name(dag_id)
    source = Source(name, f"/dags/{quote(dag_id, safe='')}/dagRuns", DAG_RUNS.key, AirflowDagRunFact)

    def begin(session):
        state = store.load_state(session, name)
        fresh = (state.pass_started_at is not None
                 and (now - state.pass_started_at).total_seconds() <= RESYNC_MAX_SECONDS)
        if fresh:
            return state
        return store.save_state(session, name, pass_started_at=now, pass_cursor="", failures=0)

    state = await store.run(begin)
    started = state.pass_started_at
    params = {"start_date_gte": (started - timedelta(days=RETENTION_DAYS)).isoformat(), "order_by": "id"}
    cursor: Optional[str] = state.pass_cursor or ""
    while cursor is not None:
        if cycle.expired():
            return False
        items, cursor = await _page(source, name, params, cursor)
        prepared = store.prepare(AirflowDagRunFact, items, now)

        def write(session, page=prepared, following=cursor):
            store.write_page(session, AirflowDagRunFact, page, now, changed_only=False)
            if following is not None:
                store.save_state(session, name, pass_cursor=following, failures=0)

        await store.run(write)

    def finish(session):
        store.finish_resync(session, dag_id, started)
        store.delete_state(session, name)

    await store.run(finish)
    return True


async def _resync(cycle: _Cycle) -> tuple[int, Optional[Exception]]:
    """Step D: reread the runs of DAGs that left the listing and came back.

    An error keeps the flag and the stored progress of that DAG and is returned, so the rest of the
    cycle still runs.
    """
    done = 0
    for dag_id in await store.run(store.resync_candidates, RESYNC_DAGS_PER_CYCLE):
        try:
            if not await _resync_dag(cycle, dag_id):
                break
        except Exception as exc:  # noqa: BLE001
            return done, exc
        done += 1
    return done, None


def _history_due(state: Any, now: datetime) -> bool:
    if not state.initial_done or state.last_success_at is None:
        return True
    age = (now - state.last_success_at).total_seconds()
    return age > RECONCILE_INTERVAL_SECONDS or (state.requested and age > RECONCILE_MIN_GAP_SECONDS)


async def _history(cycle: _Cycle, source: Source) -> bool:
    """Step E: load or repair one day slice after the other, newest first. True while a pass runs."""
    now = cycle.now
    name = source.history
    table = source.model.__table__
    state = await store.run(store.load_state, name)
    if state.pass_started_at is None:
        if not _history_due(state, now):
            return False
        state = await store.run(lambda session: store.save_state(
            session, name, pass_started_at=now, slice_index=0, slice_started_at=now, pass_cursor="",
            requested=False, failures=0))
    started = time.monotonic()
    counts = _Counts()
    try:
        while state.pass_started_at is not None and not cycle.expired():
            upper = state.pass_started_at - timedelta(seconds=SLICE_SECONDS * state.slice_index)
            lower = upper - timedelta(seconds=SLICE_SECONDS)
            if state.pass_cursor is not None:
                counts.calls += 1
                params = {"start_date_gte": lower.isoformat(), "start_date_lt": upper.isoformat(), "order_by": "id"}
                items, following = await _page(source, name, params, state.pass_cursor)
                prepared = store.prepare(source.model, items, now)

                def write(session):
                    written = store.write_page(session, source.model, prepared, now, changed_only=False)
                    return written, store.save_state(session, name, pass_cursor=following, failures=0)

                (upserted, deleted), state = await store.run(write)
                counts.fetched += len(items)
                counts.upserted += upserted
                counts.deleted += deleted
                counts.skipped += prepared.skipped
                continue
            batch = await store.run(store.delete_batch, source.model, table.c.start_date >= lower,
                                    table.c.start_date < upper, table.c.synced_at < state.slice_started_at)
            counts.deleted += batch
            if batch < DELETE_BATCH:
                state = await store.run(_advance_slice, name, lower, now)
                counts.complete = state.pass_started_at is None
    finally:
        _log_pass(source, "history", counts, state, None, started)
    return state.pass_started_at is not None


def _advance_slice(session, name: str, lower: datetime, now: datetime):
    state = store.load_state(session, name)
    values: dict[str, Any] = {"slice_index": state.slice_index + 1, "slice_started_at": now, "pass_cursor": ""}
    if not state.initial_done:
        values["loaded_from"] = lower
    if values["slice_index"] == RETENTION_DAYS:
        values.update(initial_done=True, last_success_at=now, pass_started_at=None, slice_index=None,
                      slice_started_at=None, pass_cursor=None)
    return store.save_state(session, name, **values)


async def _retention(cycle: _Cycle) -> None:
    """Step F: drop facts that started before the history window."""
    started = time.monotonic()
    since = cycle.now - timedelta(days=RETENTION_DAYS)
    expired = 0
    for source in SOURCES:
        deleted, _done = await _delete_all(cycle, source.model, source.model.__table__.c.start_date < since)
        expired += deleted
    if expired:
        logger.info("facts sync source=airflow expired=%d seconds=%.2f", expired, time.monotonic() - started)


async def _count_check(cycle: _Cycle) -> None:
    """Step G: compare stored row counts with Airflow; twice above Airflow asks for a history pass."""
    now = cycle.now
    lower = now - timedelta(days=RETENTION_DAYS - 1)
    for source in SOURCES:
        state = await store.run(store.load_state, source.history)
        if not state.initial_done or state.pass_started_at is not None:
            continue
        if state.checked_at and (now - state.checked_at).total_seconds() < DRIFT_CHECK_SECONDS:
            continue
        if cycle.expired():
            return
        in_airflow = await airflow_api.total(source.path, params={"start_date_gte": lower.isoformat()},
                                             timeout=HTTP_TIMEOUT_SECONDS)
        stored = await store.run(store.count_since, source.model, lower)
        diff = stored - in_airflow
        requested = bool(state.requested or (diff > 0 and (state.observed_total or 0) > 0))
        await store.run(lambda session, name=source.history, diff=diff, requested=requested: store.save_state(
            session, name, observed_total=diff, checked_at=now, requested=requested))
        logger.info("facts check source=%s stored=%d airflow=%d requested=%s", source.name, stored, in_airflow,
                    requested)


def _backlog(session) -> bool:
    return not all(store.load_state(session, source.history).initial_done for source in SOURCES)


async def sync(now: datetime) -> SyncStatus:
    """Run one cycle. Raises on an Airflow or database error; stored progress is kept."""
    now = store.utc(now)
    started = time.monotonic()
    cycle = _Cycle(now, started + SYNC_BUDGET_SECONDS)

    listed, missing = await _list_dags(cycle)
    for source in SOURCES:
        await _incremental(cycle, source)
    removed_dags, removed_rows = await _remove_gone(cycle)
    resynced, resync_error = await _resync(cycle)
    logger.info("facts sync source=airflow_dags listed=%d missing=%d removed_dags=%d removed_rows=%d resynced=%d "
                "seconds=%.2f", listed, missing, removed_dags, removed_rows, resynced, time.monotonic() - started)
    for source in SOURCES:
        if await _history(cycle, source):
            break
    await _retention(cycle)
    await _count_check(cycle)
    if resync_error is not None:
        raise resync_error
    return SyncStatus(backlog=await store.run(_backlog))
