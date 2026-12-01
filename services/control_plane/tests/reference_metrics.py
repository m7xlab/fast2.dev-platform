"""The metric algorithms as they ran on full API reads, kept as the reference for the stored-facts queries."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from app.services import platform_metrics as pm


def run_rollups(runs: Iterable[tuple[str, str, Optional[datetime], Optional[datetime]]], now: datetime):
    """Per-day run time (sum/avg/max of finished runs) and same-time-of-day period counts.

    ``runs`` holds (key, state, started, finished). In a past window a run that had not
    finished by the end of the window counts as ``running`` and adds no run time.
    """
    per_day: dict[tuple[str, str], list[float]] = defaultdict(list)
    period_runs: dict[tuple[str, str, str], int] = defaultdict(int)
    period_seconds: dict[tuple[str, str], float] = defaultdict(float)
    windows = pm._windows(now)
    for key, state, started, finished in runs:
        if not started:
            continue
        seconds = (finished - started).total_seconds() if finished and finished >= started else None
        if seconds is not None:
            per_day[(key, pm._day(started))].append(seconds)
        for period, start, end in windows:
            if not start <= started < end:
                continue
            done = finished is not None and finished <= end
            period_runs[(key, state if done else "running", period)] += 1
            if done and seconds is not None:
                period_seconds[(key, period)] += seconds
    durations = [([k, d, stat], fn(v)) for (k, d), v in per_day.items()
                 for stat, fn in (("sum", sum), ("avg", lambda x: sum(x) / len(x)), ("max", max))]
    return (durations,
            [([k, s, p], n) for (k, s, p), n in period_runs.items()],
            [([k, p], v) for (k, p), v in period_seconds.items()])


def _since(items: list[dict], since: datetime) -> list[dict]:
    """What the API returns for ``start_date_gte``."""
    return [i for i in items if pm._parse_ts(i.get("start_date")) and pm._parse_ts(i["start_date"]) >= since]


def airflow_samples(dags: list[dict], import_errors: int, all_runs: list[dict], all_tis: list[dict],
                    now: datetime) -> dict[str, list[tuple[list[str], float]]]:
    """Every ``fast2dev_airflow_*`` family computed from full lists, keyed by metric name."""
    _parse_ts, _day, _num = pm._parse_ts, pm._day, pm._num
    out: dict[str, Any] = {}
    out["dag_info"] = [([d["dag_id"], str(bool(d.get("is_paused"))).lower(),
                         str(bool(d.get("has_import_errors"))).lower()], 1) for d in dags]
    out["import_errors"] = [([], _num(import_errors))]

    runs = _since(all_runs, now - timedelta(days=pm.RUN_HISTORY_DAYS))
    per_day: dict[tuple[str, str, str], int] = defaultdict(int)
    last: dict[str, dict[str, Any]] = {}
    last_success: dict[str, datetime] = {}
    for r in runs:
        start = _parse_ts(r.get("start_date"))
        per_day[(r["dag_id"], r.get("state") or "unknown", _day(start))] += 1
        if start and (r["dag_id"] not in last or start > _parse_ts(last[r["dag_id"]]["start_date"])):
            last[r["dag_id"]] = r
        end = _parse_ts(r.get("end_date"))
        if r.get("state") == "success" and end and end > last_success.get(
                r["dag_id"], datetime.min.replace(tzinfo=timezone.utc)):
            last_success[r["dag_id"]] = end
    out["dag_runs"] = [([d, s, day], n) for (d, s, day), n in per_day.items()]
    durations, period_runs, period_seconds = run_rollups(
        ((r["dag_id"], r.get("state") or "unknown", _parse_ts(r.get("start_date")), _parse_ts(r.get("end_date")))
         for r in runs), now)
    out["dag_run_duration_seconds"] = durations
    out["dag_period_runs"] = period_runs
    out["dag_period_run_seconds"] = period_seconds
    out["dag_last_run_state"] = [([d, r.get("state") or "unknown"], 1) for d, r in last.items()]
    out["dag_last_run_duration_seconds"] = [
        ([d], (_parse_ts(r["end_date"]) - _parse_ts(r["start_date"])).total_seconds())
        for d, r in last.items() if r.get("end_date") and r.get("start_date")]
    out["dag_last_success_timestamp_seconds"] = [([d], ts.timestamp()) for d, ts in last_success.items()]

    tis = _since(all_tis, now - timedelta(hours=24))
    states: dict[tuple[str, str, str], int] = defaultdict(int)
    retried: dict[tuple[str, str], int] = defaultdict(int)
    task_durations: dict[tuple[str, str], list[float]] = defaultdict(list)
    waits: dict[str, list[float]] = defaultdict(list)
    for t in tis:
        key = (t["dag_id"], t["task_id"])
        states[(*key, t.get("state") or "unknown")] += 1
        if int(t.get("try_number") or 0) > 1:
            retried[key] += 1
        if t.get("duration") is not None:
            task_durations[key].append(_num(t["duration"]))
        start, queued = _parse_ts(t.get("start_date")), _parse_ts(t.get("queued_when"))
        if start and queued and start >= queued:
            waits[t["dag_id"]].append((start - queued).total_seconds())
    out["task_runs_24h"] = [([d, tk, s], n) for (d, tk, s), n in states.items()]
    out["task_retried_24h"] = [([d, tk], n) for (d, tk), n in retried.items()]
    out["task_duration_seconds_24h"] = [([d, tk, stat], fn(v)) for (d, tk), v in task_durations.items() if v
                                        for stat, fn in (("avg", lambda x: sum(x) / len(x)), ("max", max))]
    out["queue_wait_seconds_24h"] = [([d], sum(v) / len(v)) for d, v in waits.items() if v]

    local = now.astimezone(pm._tz())
    month_start = datetime(local.year, local.month, 1, tzinfo=local.tzinfo)
    since = min(month_start, now - timedelta(days=pm.TASK_HISTORY_DAYS))
    month_states: dict[tuple[str, str], int] = defaultdict(int)
    tries: dict[str, int] = defaultdict(int)
    daily: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    for t in _since(all_tis, since):
        start = _parse_ts(t.get("start_date"))
        if start and start >= month_start:
            month_states[(t["dag_id"], t.get("state") or "unknown")] += 1
            tries[t["dag_id"]] += max(int(t.get("try_number") or 1), 1)
        if start and t.get("duration") is not None:
            daily[(t["dag_id"], t["task_id"], _day(start))].append(_num(t["duration"]))
    out["task_runs_month"] = [([d, st], n) for (d, st), n in month_states.items()]
    out["task_tries_month"] = [([d], n) for d, n in tries.items()]
    out["task_daily_duration_seconds"] = [([d, tk, day, stat], fn(v)) for (d, tk, day), v in daily.items()
                                          for stat, fn in (("sum", sum), ("max", max), ("count", len))]
    return {f"fast2dev_airflow_{name}": rows for name, rows in out.items()}


def cicd_samples(workflows: list[dict], now: datetime) -> dict[str, list[tuple[list[str], float]]]:
    """Every ``fast2dev_cicd_*`` family computed from full Workflow objects, keyed by metric name."""
    since = now - timedelta(days=pm.RUN_HISTORY_DAYS)
    runs: dict[tuple[str, str, str], int] = defaultdict(int)
    active: dict[str, int] = defaultdict(int)
    facts: list[tuple[str, str, Optional[datetime], Optional[datetime]]] = []
    last: dict[str, tuple[datetime, str]] = {}
    for wf in workflows:
        meta, spec, status = wf.get("metadata") or {}, wf.get("spec") or {}, wf.get("status") or {}
        template = ((spec.get("workflowTemplateRef") or {}).get("name")
                    or (meta.get("labels") or {}).get("workflows.argoproj.io/workflow-template") or "adhoc")
        phase = status.get("phase") or "Pending"
        started = pm._parse_ts(status.get("startedAt") or meta.get("creationTimestamp"))
        if phase in ("Running", "Pending"):
            active[phase] += 1
        if not started or started < since:
            continue
        runs[(template, phase, pm._day(started))] += 1
        facts.append((template, phase, started, pm._parse_ts(status.get("finishedAt"))))
        if template not in last or started > last[template][0]:
            last[template] = (started, phase)
    durations, period_runs, period_seconds = run_rollups(facts, now)
    out = {"runs": [([t, p, d], n) for (t, p, d), n in runs.items()],
           "run_duration_seconds": durations,
           "period_runs": period_runs,
           "period_run_seconds": period_seconds,
           "active": [([p], n) for p, n in active.items()],
           "last_run_timestamp_seconds": [([t, p], ts.timestamp()) for t, (ts, p) in last.items()]}
    return {f"fast2dev_cicd_{name}": rows for name, rows in out.items()}
