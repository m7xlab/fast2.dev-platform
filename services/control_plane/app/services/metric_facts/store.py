"""Stored facts: row rules, writes, batched deletes, sync state and the metric queries.

Every function that takes a ``session`` is synchronous and runs inside one transaction
through :func:`run`, which opens a session, runs the function, commits and closes.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Optional, Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.metric_facts import (AirflowDag, AirflowDagRunFact, AirflowTaskInstanceFact, CicdWorkflowFact,
                                     PlatformSyncState)
from app.services import platform_metrics as pm

RETENTION_DAYS = pm.RUN_HISTORY_DAYS
UPSERT_CHUNK = 500
DELETE_BATCH = 2000
KEY_DELETE_CHUNK = 100
STALE_AFTER_SECONDS = 900
E2E_TAGS = frozenset({"e2e", "review"})
LONG_RUNNING_TAG = "long-running"
BASELINE_DAYS = 30
BASELINE_MIN_RUNS = 3
E2E_DAG_ID = "e2e branches"
E2E_TASK_ID = "all tasks"

_COMPARED = ("state", "try_number", "start_date", "end_date", "queued_when", "duration",
             "template", "phase", "started_at", "finished_at", "missing_since")
UNFINISHED_PHASES = ("Pending", "Running")
# States that count as a finished run/task. The first of these a row is seen in is frozen into
# first_terminal_state, so a later manual "mark success" does not rewrite the month's history.
DAG_RUN_TERMINAL = frozenset({"success", "failed"})
TASK_TERMINAL = frozenset({"success", "failed", "upstream_failed"})
_CICD_T = CicdWorkflowFact.__table__
_STATE_TIMESTAMPS = ("watermark", "pass_started_at", "pass_lower_bound", "slice_started_at", "loaded_from",
                     "checked_at", "last_success_at")
_STATE_DEFAULTS = {"initial_done": False, "failures": 0, "requested": False}


def utc(value: Any) -> Optional[datetime]:
    """A timestamp from the API or the database as an aware UTC datetime."""
    ts = pm._parse_ts(value)
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def open_session():
    from app.db import SessionLocal

    return SessionLocal()


async def run(fn: Callable[..., Any], *args: Any) -> Any:
    """Run ``fn(session, *args)`` in its own session and transaction."""
    async with open_session() as session:
        result = await session.run_sync(fn, *args)
        await session.commit()
        return result


def load_state(session: Session, source: str) -> SimpleNamespace:
    row = session.get(PlatformSyncState, source)
    values: dict[str, Any] = {"source": source}
    for column in PlatformSyncState.__table__.columns:
        if column.name == "source":
            continue
        value = getattr(row, column.name) if row is not None else _STATE_DEFAULTS.get(column.name)
        values[column.name] = utc(value) if column.name in _STATE_TIMESTAMPS else value
    return SimpleNamespace(**values)


def save_state(session: Session, source: str, **values: Any) -> SimpleNamespace:
    row = session.get(PlatformSyncState, source)
    if row is None:
        row = PlatformSyncState(source=source, **_STATE_DEFAULTS)
        session.add(row)
    for name, value in values.items():
        setattr(row, name, utc(value) if name in _STATE_TIMESTAMPS else value)
    session.flush()
    return load_state(session, source)


def delete_state(session: Session, source: str) -> None:
    row = session.get(PlatformSyncState, source)
    if row is not None:
        session.delete(row)
        session.flush()


@dataclass
class Prepared:
    """API items turned into rows: what to write, which stored keys to drop, what was skipped."""
    rows: dict[tuple, dict[str, Any]] = field(default_factory=dict)
    drop: set[tuple] = field(default_factory=set)
    skipped: int = 0

    @property
    def dag_ids(self) -> set[str]:
        return {key[0] for key in self.rows}


def _seconds(start: Optional[datetime], end: Optional[datetime]) -> Optional[float]:
    return (end - start).total_seconds() if start and end and end >= start else None


def _first_terminal(state: Optional[str], terminal: frozenset[str]) -> Optional[str]:
    """The incoming state when it is terminal, else None. Writes merge this with COALESCE."""
    return state if state in terminal else None


def _run_row(item: dict) -> dict[str, Any]:
    start, end = utc(item.get("start_date")), utc(item.get("end_date"))
    state = item.get("state") or None
    return {"dag_id": item.get("dag_id"), "run_id": item.get("dag_run_id"), "state": state,
            "first_terminal_state": _first_terminal(state, DAG_RUN_TERMINAL),
            "start_date": start, "end_date": end, "run_seconds": _seconds(start, end)}


def _task_row(item: dict) -> dict[str, Any]:
    start, queued = utc(item.get("start_date")), utc(item.get("queued_when"))
    map_index, duration = item.get("map_index"), item.get("duration")
    state = item.get("state") or None
    return {"dag_id": item.get("dag_id"), "run_id": item.get("dag_run_id"), "task_id": item.get("task_id"),
            "map_index": -1 if map_index is None else int(map_index), "state": state,
            "first_terminal_state": _first_terminal(state, TASK_TERMINAL),
            "try_number": item.get("try_number"), "start_date": start, "end_date": utc(item.get("end_date")),
            "queued_when": queued, "duration": None if duration is None else float(duration),
            "queue_wait_seconds": _seconds(queued, start)}


def _pk(model) -> list[sa.Column]:
    return list(model.__table__.primary_key.columns)


def _fits(table: sa.Table, row: dict[str, Any]) -> bool:
    for column in table.columns:
        value = row.get(column.name)
        if column.primary_key and value is None:
            return False
        length = getattr(column.type, "length", None)
        if length and isinstance(value, str) and len(value) > length:
            return False
    return True


def prepare(model, items: Iterable[dict], now: datetime) -> Prepared:
    """Apply the row rules: UTC timestamps, derived seconds, window, length check, one row per key."""
    table = model.__table__
    build = _run_row if model is AirflowDagRunFact else _task_row
    keys = [c.name for c in _pk(model)]
    since = now - timedelta(days=RETENTION_DAYS)
    out = Prepared()
    for item in items:
        row = build(item)
        if not _fits(table, row):
            out.skipped += 1
            continue
        key = tuple(row[name] for name in keys)
        if row["start_date"] is None or row["start_date"] < since:
            out.rows.pop(key, None)
            out.drop.add(key)
            continue
        out.drop.discard(key)
        row["synced_at"] = now
        out.rows[key] = row
    return out


def _chunks(rows: Sequence, size: int):
    for i in range(0, len(rows), size):
        yield rows[i:i + size]


def upsert_facts(session: Session, model, rows: Iterable[dict[str, Any]], *, changed_only: bool) -> int:
    """Insert or update fact rows, 500 per statement. Returns the number of rows written.

    With ``changed_only`` an existing row is rewritten only when one of its source fields differs,
    so ``synced_at`` keeps the time of the last real change. A stored unfinished workflow is always
    rewritten: its ``synced_at`` is what tells that the read still returned it.
    """
    table = model.__table__
    keys = [c.name for c in _pk(model)]
    unique = list({tuple(row[name] for name in keys): row for row in rows}.values())
    written = 0
    for chunk in _chunks(unique, UPSERT_CHUNK):
        stmt = pg_insert(table).values(chunk)
        where = None
        if changed_only:
            differs = [table.c[name].is_distinct_from(stmt.excluded[name]) for name in _COMPARED if name in table.c]
            if table is _CICD_T:
                differs.append(table.c.phase.in_(UNFINISHED_PHASES))
            where = sa.or_(*differs)
        assignments = {c.name: stmt.excluded[c.name] for c in table.columns if not c.primary_key}
        if "first_terminal_state" in table.c:
            # Write-once: keep the frozen value once set; take the new one only when none is stored yet.
            assignments["first_terminal_state"] = sa.func.coalesce(
                table.c.first_terminal_state, stmt.excluded.first_terminal_state)
        stmt = stmt.on_conflict_do_update(index_elements=_pk(model), set_=assignments, where=where)
        written += session.execute(stmt).rowcount
    return written


def delete_keys(session: Session, model, keys: Iterable[tuple]) -> int:
    table = model.__table__
    deleted = 0
    for chunk in _chunks(list(keys), KEY_DELETE_CHUNK):
        deleted += session.execute(sa.delete(table).where(sa.tuple_(*_pk(model)).in_(chunk))).rowcount
    return deleted


def delete_batch_stmt(model, *conditions: Any, limit: int = DELETE_BATCH) -> sa.Delete:
    pk = _pk(model)
    return sa.delete(model.__table__).where(sa.tuple_(*pk).in_(sa.select(*pk).where(*conditions).limit(limit)))


def delete_batch(session: Session, model, *conditions: Any) -> int:
    """Delete at most DELETE_BATCH rows that match; the caller repeats until a batch is short."""
    return session.execute(delete_batch_stmt(model, *conditions)).rowcount


def write_page(session: Session, model, prepared: Prepared, now: datetime, *, changed_only: bool) -> tuple[int, int]:
    """Write one page of items: upsert, drop out-of-window keys, make sure the DAG rows exist."""
    upserted = upsert_facts(session, model, prepared.rows.values(), changed_only=changed_only)
    deleted = delete_keys(session, model, prepared.drop)
    ensure_dags(session, prepared.dag_ids, now)
    return upserted, deleted


_DAG = AirflowDag.__table__


def upsert_dags(session: Session, dags: Iterable[dict], now: datetime) -> int:
    rows = {}
    for d in dags:
        dag_id = d.get("dag_id")
        if not isinstance(dag_id, str) or len(dag_id) > _DAG.c.dag_id.type.length:
            continue
        tags = {t.get("name") for t in d.get("tags") or [] if isinstance(t, dict)}
        rows[dag_id] = {"dag_id": dag_id, "is_paused": bool(d.get("is_paused")),
                        "has_import_errors": bool(d.get("has_import_errors")), "is_stale": bool(d.get("is_stale")),
                        "last_seen_at": now, "missing_since": None, "missed_listings": 0, "resync_pending": False,
                        "is_e2e": E2E_TAGS <= tags, "is_long_running": LONG_RUNNING_TAG in tags}
    for chunk in _chunks(list(rows.values()), UPSERT_CHUNK):
        stmt = pg_insert(_DAG).values(chunk)
        stmt = stmt.on_conflict_do_update(index_elements=[_DAG.c.dag_id], set_={
            "is_paused": stmt.excluded.is_paused,
            "has_import_errors": stmt.excluded.has_import_errors,
            "is_stale": stmt.excluded.is_stale,
            "is_long_running": stmt.excluded.is_long_running,
            "last_seen_at": stmt.excluded.last_seen_at,
            "missing_since": sa.null(),
            "missed_listings": 0,
            "resync_pending": sa.or_(_DAG.c.resync_pending,
                                     sa.and_(_DAG.c.missing_since.is_not(None), _DAG.c.last_seen_at.is_not(None))),
            "is_e2e": stmt.excluded.is_e2e,
        })
        session.execute(stmt)
    return len(rows)


def mark_missing(session: Session, now: datetime) -> int:
    """Count one more missed listing for every DAG the listing of ``now`` did not contain."""
    return session.execute(
        sa.update(_DAG).where(sa.or_(_DAG.c.last_seen_at.is_(None), _DAG.c.last_seen_at < now))
        .values(missing_since=sa.func.coalesce(_DAG.c.missing_since, now),
                missed_listings=_DAG.c.missed_listings + 1)).rowcount


def ensure_dags(session: Session, dag_ids: Iterable[str], now: datetime) -> None:
    rows = [{"dag_id": d, "is_paused": False, "has_import_errors": False, "is_stale": False, "last_seen_at": None,
             "missing_since": now, "missed_listings": 0, "resync_pending": False, "is_e2e": False}
            for d in sorted(set(dag_ids))]
    for chunk in _chunks(rows, UPSERT_CHUNK):
        session.execute(pg_insert(_DAG).values(chunk).on_conflict_do_nothing(index_elements=[_DAG.c.dag_id]))


def gone_dags(session: Session, missing_before: datetime, min_missed: int) -> list[str]:
    return list(session.execute(
        sa.select(_DAG.c.dag_id).where(_DAG.c.missing_since <= missing_before, _DAG.c.missed_listings >= min_missed)
        .order_by(_DAG.c.dag_id)).scalars())


def delete_dag_if_empty(session: Session, dag_id: str) -> bool:
    for model in (AirflowDagRunFact, AirflowTaskInstanceFact):
        table = model.__table__
        if session.execute(sa.select(table.c.dag_id).where(table.c.dag_id == dag_id).limit(1)).first():
            return False
    session.execute(sa.delete(_DAG).where(_DAG.c.dag_id == dag_id))
    return True


def resync_candidates(session: Session, limit: int) -> list[str]:
    return list(session.execute(
        sa.select(_DAG.c.dag_id).where(_DAG.c.resync_pending, _DAG.c.missing_since.is_(None))
        .order_by(_DAG.c.dag_id).limit(limit)).scalars())


def finish_resync(session: Session, dag_id: str, started: datetime) -> int:
    """Drop the runs a returned DAG no longer has, and the task instances of those runs.

    ``started`` is when the resync read its first page; every run it read was written after that.
    """
    runs, tasks = AirflowDagRunFact.__table__, AirflowTaskInstanceFact.__table__
    deleted = session.execute(sa.delete(runs).where(runs.c.dag_id == dag_id, runs.c.synced_at < started)).rowcount
    deleted += session.execute(sa.delete(tasks).where(
        tasks.c.dag_id == dag_id,
        tasks.c.run_id.not_in(sa.select(runs.c.run_id).where(runs.c.dag_id == dag_id)))).rowcount
    session.execute(sa.update(_DAG).where(_DAG.c.dag_id == dag_id).values(resync_pending=False))
    return deleted


def q_count_since(model, lower: datetime) -> sa.Select:
    table = model.__table__
    leaving = sa.select(_DAG.c.dag_id).where(_DAG.c.missing_since.is_not(None))
    return (sa.select(sa.func.count()).select_from(table)
            .where(table.c.start_date >= lower, table.c.dag_id.not_in(leaving)))


def count_since(session: Session, model, lower: datetime) -> int:
    """Stored facts since ``lower``, without the DAGs that are out of the listing and wait for removal."""
    return int(session.execute(q_count_since(model, lower)).scalar_one())


@dataclass(frozen=True)
class RunColumns:
    """The columns of a run source the run queries need (DAG runs or CI/CD workflows)."""
    table: sa.FromClause
    key: sa.Column
    tiebreak: sa.Column
    state: sa.Column
    start: sa.Column
    end: sa.Column
    seconds: sa.Column
    conditions: tuple = ()
    first_terminal: Optional[sa.Column] = None


def _text(value: str):
    return sa.cast(sa.literal(value), sa.String)


_RUNS_T = AirflowDagRunFact.__table__
_TASKS_T = AirflowTaskInstanceFact.__table__


def _exported(facts: sa.Table, *columns: Any, e2e_only: bool = False) -> sa.Select:
    """Facts of the DAGs a listing has classified, joined to their DAG row."""
    listed = [_DAG.c.last_seen_at.is_not(None)] + ([_DAG.c.is_e2e] if e2e_only else [])
    return sa.select(*columns).select_from(facts.join(_DAG, _DAG.c.dag_id == facts.c.dag_id)).where(*listed)


def _grouped(column: sa.Column, group_value: str):
    """The column's own value, or the one group value for every E2E DAG."""
    return sa.case((_DAG.c.is_e2e, _text(group_value)), else_=column).label(column.name)


_RUN_FIELDS = (_RUNS_T.c.run_id, _RUNS_T.c.state, _RUNS_T.c.first_terminal_state, _RUNS_T.c.start_date,
               _RUNS_T.c.end_date, _RUNS_T.c.run_seconds)
_RUNS_X = _exported(_RUNS_T, _grouped(_RUNS_T.c.dag_id, E2E_DAG_ID), *_RUN_FIELDS, _DAG.c.is_e2e).subquery("runs")
_TASKS_X = _exported(
    _TASKS_T, _grouped(_TASKS_T.c.dag_id, E2E_DAG_ID), _grouped(_TASKS_T.c.task_id, E2E_TASK_ID), _TASKS_T.c.state,
    _TASKS_T.c.first_terminal_state, _TASKS_T.c.try_number, _TASKS_T.c.duration, _TASKS_T.c.queue_wait_seconds,
    _TASKS_T.c.start_date).subquery("tasks")
_E2E_RUNS = _exported(_RUNS_T, _RUNS_T.c.dag_id, *_RUN_FIELDS, e2e_only=True).subquery("e2e_runs")


def _run_columns(src: sa.Subquery) -> RunColumns:
    return RunColumns(src, src.c.dag_id, src.c.run_id, src.c.state, src.c.start_date, src.c.end_date,
                      src.c.run_seconds, first_terminal=src.c.first_terminal_state)


DAG_RUNS = _run_columns(_RUNS_X)
E2E_BRANCH_RUNS = _run_columns(_E2E_RUNS)
CICD_RUNS = RunColumns(_CICD_T, _CICD_T.c.template, _CICD_T.c.uid, _CICD_T.c.phase, _CICD_T.c.started_at,
                       _CICD_T.c.finished_at, _CICD_T.c.run_seconds, (_CICD_T.c.missing_since.is_(None),))


def mark_workflows_missing_stmt(now: datetime) -> sa.Update:
    return (sa.update(_CICD_T)
            .where(_CICD_T.c.phase.in_(UNFINISHED_PHASES), _CICD_T.c.synced_at < now)
            .values(missing_since=sa.func.coalesce(_CICD_T.c.missing_since, now)))


def mark_workflows_missing(session: Session, now: datetime) -> int:
    """Hide the unfinished workflows that the read of ``now`` did not return."""
    return session.execute(mark_workflows_missing_stmt(now)).rowcount


def q_oldest_unfinished_workflow() -> sa.Select:
    return sa.select(sa.func.min(_CICD_T.c.started_at)).where(_CICD_T.c.phase.in_(UNFINISHED_PHASES))


def oldest_unfinished_workflow(session: Session) -> Optional[datetime]:
    return utc(session.execute(q_oldest_unfinished_workflow()).scalar())


def day_buckets(first: date, last: date, tz) -> list[tuple[str, datetime, datetime]]:
    """(label, start, end) in UTC for each local date from ``first`` to the day after ``last``."""
    out = []
    day, stop = first, last + timedelta(days=1)
    while day <= stop:
        following = day + timedelta(days=1)
        out.append((day.strftime("%Y-%m-%d"),
                    datetime(day.year, day.month, day.day, tzinfo=tz).astimezone(timezone.utc),
                    datetime(following.year, following.month, following.day, tzinfo=tz).astimezone(timezone.utc)))
        day = following
    return out


def buckets_between(since: datetime, now: datetime, tz) -> list[tuple[str, datetime, datetime]]:
    return day_buckets(since.astimezone(tz).date(), now.astimezone(tz).date(), tz)


def _day_case(column, buckets):
    return sa.case(*[(sa.and_(column >= start, column < end), _text(label)) for label, start, end in buckets])


def q_runs_per_day(src: RunColumns, since: datetime, buckets) -> sa.Select:
    """Q1: runs per key, state and local start day."""
    x = (sa.select(src.key.label("k"), sa.func.coalesce(src.state, _text("unknown")).label("state"),
                   _day_case(src.start, buckets).label("day"))
         .where(src.start >= since, src.start < buckets[-1][2], *src.conditions).subquery("x"))
    return sa.select(x.c.k, x.c.state, x.c.day, sa.func.count()).group_by(x.c.k, x.c.state, x.c.day)


def q_run_seconds_per_day(src: RunColumns, since: datetime, buckets) -> sa.Select:
    """Q2: sum, count and max of the run time of finished runs per key and local start day."""
    x = (sa.select(src.key.label("k"), _day_case(src.start, buckets).label("day"), src.seconds.label("secs"))
         .where(src.start >= since, src.start < buckets[-1][2], src.seconds.is_not(None), *src.conditions)
         .subquery("x"))
    return (sa.select(x.c.k, x.c.day, sa.func.sum(x.c.secs), sa.func.count(x.c.secs), sa.func.max(x.c.secs))
            .group_by(x.c.k, x.c.day))


def q_late_runs(src: RunColumns, after: datetime) -> sa.Select:
    """Runs that start after the last day bucket; their day label is worked out row by row."""
    return (sa.select(src.key, sa.func.coalesce(src.state, _text("unknown")), src.start, src.seconds)
            .where(src.start >= after, *src.conditions))


def q_run_outcomes_per_day(src: RunColumns, since: datetime, buckets) -> sa.Select:
    """Frozen first-terminal outcomes (success/failed) per key and local start day, within the buckets."""
    x = (sa.select(src.key.label("k"), src.first_terminal.label("outcome"),
                   _day_case(src.start, buckets).label("day"))
         .where(src.start >= since, src.start < buckets[-1][2], src.first_terminal.is_not(None), *src.conditions)
         .subquery("ox"))
    return sa.select(x.c.k, x.c.outcome, x.c.day, sa.func.count()).group_by(x.c.k, x.c.outcome, x.c.day)


def q_late_run_outcomes(src: RunColumns, after: datetime) -> sa.Select:
    """Frozen outcomes of runs that start after the last day bucket; day worked out row by row."""
    return (sa.select(src.key, src.first_terminal, src.start)
            .where(src.start >= after, src.first_terminal.is_not(None), *src.conditions))


def run_outcomes(session: Session, src: RunColumns, now: datetime, since: datetime, tz) -> Rows:
    """Per-day counts of the frozen first-terminal outcome, immune to a later manual mark-success."""
    buckets = buckets_between(since, now, tz)
    rows: Rows = [([k, outcome, day], int(n))
                  for k, outcome, day, n in session.execute(q_run_outcomes_per_day(src, since, buckets))]
    late: dict[tuple, int] = {}
    for k, outcome, start in session.execute(q_late_run_outcomes(src, buckets[-1][2])):
        day = _late_day(start, tz)
        late[(k, outcome, day)] = late.get((k, outcome, day), 0) + 1
    rows += [([k, outcome, day], n) for (k, outcome, day), n in late.items()]
    return rows


def q_period_runs(src: RunColumns, since: datetime, start: datetime, end: datetime) -> sa.Select:
    """Q3: runs started inside one window; a run not finished by the window end counts as running."""
    done = sa.and_(src.end.is_not(None), src.end <= end)
    x = (sa.select(src.key.label("k"),
                   sa.case((done, sa.func.coalesce(src.state, _text("unknown"))), else_=_text("running")).label("st"),
                   sa.case((done, src.seconds)).label("secs"))
         .where(src.start >= since, src.start >= start, src.start < end, *src.conditions).subquery("x"))
    return (sa.select(x.c.k, x.c.st, sa.func.count(), sa.func.sum(x.c.secs), sa.func.count(x.c.secs))
            .group_by(x.c.k, x.c.st))


def q_last_runs(src: RunColumns, since: datetime) -> sa.Select:
    """Q4: the runs with the latest start per key, lowest tiebreak first."""
    m = (sa.select(src.key.label("k"), sa.func.max(src.start).label("s"))
         .where(src.start >= since, *src.conditions).group_by(src.key).subquery("m"))
    return (sa.select(src.key, src.tiebreak, src.state, src.start, src.end)
            .select_from(src.table.join(m, sa.and_(m.c.k == src.key, m.c.s == src.start)))
            .where(*src.conditions).order_by(src.key, src.tiebreak))


def q_last_success(since: datetime) -> sa.Select:
    """Q5: end of the latest successful DAG run; the E2E group has none."""
    t = _RUNS_X
    return (sa.select(t.c.dag_id, sa.func.max(t.c.end_date))
            .where(t.c.start_date >= since, t.c.state == _text("success"), t.c.end_date.is_not(None),
                   sa.not_(t.c.is_e2e))
            .group_by(t.c.dag_id))


def q_tasks_24h(since: datetime) -> sa.Select:
    """Q6: task instances per DAG, task and state with retries and duration."""
    t = _TASKS_X
    x = (sa.select(t.c.dag_id, t.c.task_id, sa.func.coalesce(t.c.state, _text("unknown")).label("state"),
                   sa.case((t.c.try_number > 1, sa.literal_column("1")), else_=sa.literal_column("0")).label("retried"),
                   t.c.duration)
         .where(t.c.start_date >= since).subquery("x"))
    return (sa.select(x.c.dag_id, x.c.task_id, x.c.state, sa.func.count(), sa.func.sum(x.c.retried),
                      sa.func.sum(x.c.duration), sa.func.count(x.c.duration), sa.func.max(x.c.duration))
            .group_by(x.c.dag_id, x.c.task_id, x.c.state))


def q_queue_wait(since: datetime) -> sa.Select:
    """Q7: sum and count of the queue wait per DAG."""
    t = _TASKS_X
    return (sa.select(t.c.dag_id, sa.func.sum(t.c.queue_wait_seconds), sa.func.count(t.c.queue_wait_seconds))
            .where(t.c.start_date >= since, t.c.queue_wait_seconds.is_not(None)).group_by(t.c.dag_id))


def q_tasks_month(month_start: datetime) -> sa.Select:
    """Q8: task instances and tries per DAG and state since the start of the month."""
    t = _TASKS_X
    x = (sa.select(t.c.dag_id, sa.func.coalesce(t.c.state, _text("unknown")).label("state"),
                   sa.case((sa.or_(t.c.try_number.is_(None), t.c.try_number < 1), sa.literal_column("1")),
                           else_=t.c.try_number).label("tries"))
         .where(t.c.start_date >= month_start).subquery("x"))
    return sa.select(x.c.dag_id, x.c.state, sa.func.count(), sa.func.sum(x.c.tries)).group_by(x.c.dag_id, x.c.state)


def q_task_outcomes_month(month_start: datetime) -> sa.Select:
    """Q8b: task instances this month by frozen first-terminal outcome (success/failed/upstream_failed)."""
    t = _TASKS_X
    x = (sa.select(t.c.dag_id, t.c.first_terminal_state.label("outcome"))
         .where(t.c.start_date >= month_start, t.c.first_terminal_state.is_not(None)).subquery("tox"))
    return sa.select(x.c.dag_id, x.c.outcome, sa.func.count()).group_by(x.c.dag_id, x.c.outcome)


def q_task_daily(since: datetime, buckets) -> sa.Select:
    """Q9: sum, max and count of task duration per DAG, task and local start day."""
    t = _TASKS_X
    x = (sa.select(t.c.dag_id, t.c.task_id, _day_case(t.c.start_date, buckets).label("day"), t.c.duration)
         .where(t.c.start_date >= since, t.c.start_date < buckets[-1][2], t.c.duration.is_not(None)).subquery("x"))
    return (sa.select(x.c.dag_id, x.c.task_id, x.c.day, sa.func.sum(x.c.duration), sa.func.max(x.c.duration),
                      sa.func.count(x.c.duration))
            .group_by(x.c.dag_id, x.c.task_id, x.c.day))


def q_late_tasks(after: datetime) -> sa.Select:
    """Finished task instances that start after the last day bucket."""
    t = _TASKS_X
    return (sa.select(t.c.dag_id, t.c.task_id, t.c.start_date, t.c.duration)
            .where(t.c.start_date >= after, t.c.duration.is_not(None)))


def _late_day(start: Any, tz) -> str:
    return utc(start).astimezone(tz).strftime("%Y-%m-%d")


def q_running_runs() -> sa.Select:
    """DAG runs that have not finished, with no time window: a run stuck for days stays visible."""
    return (sa.select(_RUNS_T.c.dag_id, _RUNS_T.c.run_id, _RUNS_T.c.start_date, _DAG.c.is_long_running)
            .select_from(_RUNS_T.join(_DAG, _DAG.c.dag_id == _RUNS_T.c.dag_id))
            .where(_RUNS_T.c.state == _text("running"), _RUNS_T.c.end_date.is_(None),
                   _RUNS_T.c.start_date.is_not(None), _DAG.c.last_seen_at.is_not(None), sa.not_(_DAG.c.is_e2e))
            .order_by(_RUNS_T.c.dag_id, _RUNS_T.c.run_id))


def q_p95_neighbours(since: datetime) -> sa.Select:
    """The two successful runs around the 95th percentile of each production DAG.

    Ranks the run times per DAG in the database, so at most two rows per DAG leave it,
    whatever the number of runs. ``//`` is integer division on every dialect.
    """
    rank = sa.func.row_number().over(partition_by=_RUNS_T.c.dag_id, order_by=_RUNS_T.c.run_seconds) - 1
    total = sa.func.count().over(partition_by=_RUNS_T.c.dag_id)
    x = (sa.select(_RUNS_T.c.dag_id, _RUNS_T.c.run_seconds, rank.label("rn"), total.label("n"))
         .select_from(_RUNS_T.join(_DAG, _DAG.c.dag_id == _RUNS_T.c.dag_id))
         .where(_RUNS_T.c.state == _text("success"), _RUNS_T.c.start_date >= since,
                _RUNS_T.c.run_seconds.is_not(None), sa.not_(_DAG.c.is_e2e))
         .subquery("ranked"))
    low = ((x.c.n - 1) * 95) // 100
    return (sa.select(x.c.dag_id, x.c.n, x.c.rn, x.c.run_seconds)
            .where(x.c.n >= BASELINE_MIN_RUNS, x.c.rn >= low, x.c.rn <= low + 1)
            .order_by(x.c.dag_id, x.c.rn))


def running_rows(session: Session, now: datetime) -> dict[str, "Rows"]:
    """Start of every unfinished production DAG run, and the usual run time per DAG.

    The usual run time is the 95th percentile (linear interpolation, as PostgreSQL's
    percentile_cont) of the successful runs of the last ``BASELINE_DAYS`` days, only for
    DAGs with at least ``BASELINE_MIN_RUNS`` of them.
    """
    started = [([dag_id, run_id, _flag(long_running)], utc(start).timestamp())
               for dag_id, run_id, start, long_running in session.execute(q_running_runs())]
    around: dict[str, tuple[int, list[float]]] = {}
    for dag_id, n, _rank, secs in session.execute(q_p95_neighbours(now - timedelta(days=BASELINE_DAYS))):
        around.setdefault(dag_id, (int(n), []))[1].append(float(secs))
    p95: Rows = []
    for dag_id, (n, values) in sorted(around.items()):
        position = (n - 1) * 0.95
        low = values[0]
        high = values[1] if len(values) > 1 else low
        p95.append(([dag_id], low + (high - low) * (position - int(position))))
    return {"dag_run_running_started_timestamp_seconds": started, "dag_run_duration_p95_seconds": p95}


def q_dag_info() -> sa.Select:
    return (sa.select(_DAG.c.dag_id, _DAG.c.is_paused, _DAG.c.has_import_errors, _DAG.c.is_e2e)
            .where(_DAG.c.last_seen_at.is_not(None), sa.not_(_DAG.c.is_stale)).order_by(_DAG.c.dag_id))


Rows = list[tuple[list[str], float]]


def run_rollups(session: Session, src: RunColumns, now: datetime, since: datetime, tz) -> dict[str, Rows]:
    """Per-day counts and run time, the period windows and the latest run per key (Q1 to Q4).

    The day buckets end with tomorrow; a run that starts later still gets its own day.
    """
    buckets = buckets_between(since, now, tz)
    out: dict[str, Rows] = {}
    out["runs"] = [([k, state, day], int(n))
                   for k, state, day, n in session.execute(q_runs_per_day(src, since, buckets))]
    per_day = [(k, day, float(total), int(count), float(longest)) for k, day, total, count, longest
               in session.execute(q_run_seconds_per_day(src, since, buckets))]
    late_runs: dict[tuple, int] = {}
    late_seconds: dict[tuple, list[float]] = {}
    for k, state, start, seconds in session.execute(q_late_runs(src, buckets[-1][2])):
        day = _late_day(start, tz)
        late_runs[(k, state, day)] = late_runs.get((k, state, day), 0) + 1
        if seconds is not None:
            late_seconds.setdefault((k, day), []).append(float(seconds))
    out["runs"] += [([k, state, day], n) for (k, state, day), n in late_runs.items()]
    per_day += [(k, day, sum(values), len(values), max(values)) for (k, day), values in late_seconds.items()]
    durations: Rows = []
    for k, day, total, count, longest in per_day:
        durations += [([k, day, "sum"], total), ([k, day, "avg"], total / count), ([k, day, "max"], longest)]
    out["run_duration_seconds"] = durations
    period_runs: Rows = []
    period_seconds: Rows = []
    for period, start, end in pm._windows(now):
        seconds: dict[str, list[float]] = {}
        for k, state, n, total, count in session.execute(q_period_runs(src, since, utc(start), utc(end))):
            period_runs.append(([k, state, period], int(n)))
            acc = seconds.setdefault(k, [0.0, 0])
            acc[0] += float(total or 0.0)
            acc[1] += int(count)
        period_seconds += [([k, period], total) for k, (total, count) in seconds.items() if count > 0]
    out["period_runs"], out["period_run_seconds"] = period_runs, period_seconds
    last: dict[str, tuple] = {}
    for k, _tiebreak, state, start, end in session.execute(q_last_runs(src, since)):
        last.setdefault(k, (state, utc(start), utc(end)))
    out["last"] = last  # type: ignore[assignment]
    return out


RUN_QUERIES = 8


def _flag(value: Any) -> str:
    return str(bool(value)).lower()


def dag_info_rows(listed: Iterable[tuple]) -> Rows:
    """One row per production DAG, then the number of E2E DAGs per paused and import-error flag."""
    rows: Rows = []
    e2e: dict[tuple[str, str], int] = {}
    for dag_id, paused, broken, is_e2e in listed:
        if is_e2e:
            e2e[(_flag(paused), _flag(broken))] = e2e.get((_flag(paused), _flag(broken)), 0) + 1
        else:
            rows.append(([dag_id, _flag(paused), _flag(broken)], 1))
    return rows + [([E2E_DAG_ID, *flags], n) for flags, n in sorted(e2e.items())]


def e2e_last_run(session: Session, since: datetime) -> Optional[tuple]:
    """(state, start, end) of the E2E group: failed while any branch's latest run failed, else the newest run."""
    branches: dict[str, tuple] = {}
    for dag_id, _tiebreak, state, start, end in session.execute(q_last_runs(E2E_BRANCH_RUNS, since)):
        branches.setdefault(dag_id, (state, utc(start), utc(end)))
    if not branches:
        return None
    newest = min(branches, key=lambda dag_id: (-branches[dag_id][1].timestamp(), dag_id))
    state, start, end = branches[newest]
    if any(branch[0] == "failed" for branch in branches.values()):
        state = "failed"
    return state, start, end


@dataclass
class AirflowMetrics:
    """Rows of every Airflow metric family whose data is loaded, and why the source is degraded."""
    families: dict[str, Rows] = field(default_factory=dict)
    not_ready_reason: Optional[str] = None
    lag_reason: Optional[str] = None
    queries: int = 0


def airflow_metrics(session: Session, now: datetime, tz) -> AirflowMetrics:
    started = time.monotonic()
    now = utc(now)
    out = AirflowMetrics()
    fam = out.families
    since_runs = now - timedelta(days=RETENTION_DAYS)
    since_24h = now - timedelta(hours=24)
    local = now.astimezone(tz)
    month_start = datetime(local.year, local.month, 1, tzinfo=tz).astimezone(timezone.utc)
    since_daily = min(month_start, now - timedelta(days=pm.TASK_HISTORY_DAYS))

    dags = load_state(session, "airflow_dags")
    if dags.last_success_at:
        fam["dag_info"] = dag_info_rows(session.execute(q_dag_info()))
        fam["import_errors"] = [([], float(dags.observed_total or 0))]
        out.queries += 1

    runs_ready = load_state(session, "airflow_dag_runs_history").initial_done
    if runs_ready:
        rolled = run_rollups(session, DAG_RUNS, now, since_runs, tz)
        fam["dag_runs"] = rolled["runs"]
        fam["dag_run_duration_seconds"] = rolled["run_duration_seconds"]
        fam["dag_period_runs"] = rolled["period_runs"]
        fam["dag_period_run_seconds"] = rolled["period_run_seconds"]
        last: dict[str, tuple] = rolled["last"]  # type: ignore[assignment]
        e2e_last = e2e_last_run(session, since_runs)
        if e2e_last:
            last[E2E_DAG_ID] = e2e_last
        fam["dag_last_run_state"] = [([d, state or "unknown"], 1) for d, (state, _s, _e) in last.items()]
        fam["dag_last_run_duration_seconds"] = [([d], (end - start).total_seconds())
                                                for d, (_state, start, end) in last.items() if end]
        fam["dag_last_success_timestamp_seconds"] = [
            ([d], utc(ts).timestamp()) for d, ts in session.execute(q_last_success(since_runs))]
        fam["dag_run_outcomes"] = run_outcomes(session, DAG_RUNS, now, since_runs, tz)
        fam.update(running_rows(session, now))
        out.queries += RUN_QUERIES + 6

    tasks = load_state(session, "airflow_task_instances_history")

    def loaded(bound: datetime) -> bool:
        return bool(tasks.initial_done or (tasks.loaded_from and tasks.loaded_from <= bound))

    if loaded(since_24h):
        runs_24h: Rows = []
        folded: dict[tuple[str, str], list] = {}
        for d, task, state, n, retried, total, count, longest in session.execute(q_tasks_24h(since_24h)):
            runs_24h.append(([d, task, state], int(n)))
            acc = folded.setdefault((d, task), [0, 0.0, 0, None])
            acc[0] += int(retried or 0)
            acc[1] += float(total or 0.0)
            acc[2] += int(count)
            if longest is not None:
                acc[3] = float(longest) if acc[3] is None else max(acc[3], float(longest))
        fam["task_runs_24h"] = runs_24h
        fam["task_retried_24h"] = [([d, task], acc[0]) for (d, task), acc in folded.items() if acc[0] > 0]
        fam["task_duration_seconds_24h"] = [
            ([d, task, stat], value) for (d, task), acc in folded.items() if acc[2] > 0
            for stat, value in (("avg", acc[1] / acc[2]), ("max", acc[3]))]
        fam["queue_wait_seconds_24h"] = [([d], float(total) / int(count))
                                         for d, total, count in session.execute(q_queue_wait(since_24h))]
        out.queries += 2
    if loaded(month_start):
        month: Rows = []
        tries: dict[str, int] = {}
        for d, state, n, attempts in session.execute(q_tasks_month(month_start)):
            month.append(([d, state], int(n)))
            tries[d] = tries.get(d, 0) + int(attempts)
        fam["task_runs_month"] = month
        fam["task_tries_month"] = [([d], n) for d, n in tries.items()]
        fam["task_run_outcomes_month"] = [([d, outcome], int(n))
                                          for d, outcome, n in session.execute(q_task_outcomes_month(month_start))]
        out.queries += 2
    if loaded(since_daily):
        daily: Rows = []
        buckets = buckets_between(since_daily, now, tz)
        per_day = [(d, task, day, float(total), float(longest), int(count)) for d, task, day, total, longest, count
                   in session.execute(q_task_daily(since_daily, buckets))]
        late: dict[tuple, list[float]] = {}
        for d, task, start, duration in session.execute(q_late_tasks(buckets[-1][2])):
            late.setdefault((d, task, _late_day(start, tz)), []).append(float(duration))
        per_day += [(d, task, day, sum(values), max(values), len(values)) for (d, task, day), values in late.items()]
        for d, task, day, total, longest, count in per_day:
            daily += [([d, task, day, "sum"], total), ([d, task, day, "max"], longest), ([d, task, day, "count"], count)]
        fam["task_daily_duration_seconds"] = daily
        out.queries += 2

    if not runs_ready:
        out.not_ready_reason = "DAG run history is still loading"
    elif not loaded(since_24h):
        out.not_ready_reason = "task instance history of the last 24h is still loading"
    for source in ("airflow_dag_runs", "airflow_task_instances"):
        watermark = load_state(session, source).watermark
        if watermark is None:
            out.lag_reason = f"{source}: no completed sync yet"
        elif (now - watermark).total_seconds() > STALE_AFTER_SECONDS:
            out.lag_reason = f"{source}: last completed sync started at {watermark.isoformat()}"
        if out.lag_reason:
            break
    pm.logger.info("facts metrics source=%s queries=%d seconds=%.2f", "airflow", out.queries,
                   time.monotonic() - started)
    return out


@dataclass
class CicdMetrics:
    """Rows of every stored CI/CD metric family that is loaded, and why the source is degraded."""
    families: dict[str, Rows] = field(default_factory=dict)
    not_ready_reason: Optional[str] = None
    lag_reason: Optional[str] = None
    queries: int = 0


def cicd_metrics(session: Session, now: datetime, tz, archive_on: bool) -> CicdMetrics:
    started = time.monotonic()
    now = utc(now)
    out = CicdMetrics()
    if load_state(session, "cicd_workflows_history").initial_done:
        rolled = run_rollups(session, CICD_RUNS, now, now - timedelta(days=RETENTION_DAYS), tz)
        last: dict[str, tuple] = rolled.pop("last")  # type: ignore[assignment]
        out.families.update(rolled)
        out.families["last_run_timestamp_seconds"] = [([template, phase], start.timestamp())
                                                      for template, (phase, start, _end) in last.items()]
        out.queries += RUN_QUERIES
    else:
        out.not_ready_reason = "CI/CD run history is still loading"
    if archive_on:
        watermark = load_state(session, "cicd_workflows").watermark
        if watermark is None:
            out.lag_reason = "cicd_workflows: no completed archive read yet"
        elif (now - watermark).total_seconds() > STALE_AFTER_SECONDS:
            out.lag_reason = f"cicd_workflows: last completed archive read started at {watermark.isoformat()}"
    pm.logger.info("facts metrics source=%s queries=%d seconds=%.2f", "cicd", out.queries, time.monotonic() - started)
    return out
