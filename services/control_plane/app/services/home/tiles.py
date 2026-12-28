"""Landing page tiles.

Every tile is computed from Prometheus by one background refresher and stored in
Valkey, so the number of people with the page open never changes Prometheus load.
Payload shape (all keys always present):

    {"status": ok|warn|bad|unknown, "value", "unit", "caption",
     "stats": [{"label", "value", "unit", "status"}],
     "series": [{"x", "y"}], "rows": [{"label", "value", "unit", "status", "hint"}]}
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional

import httpx

from app.config import settings
from app.services.prometheus import PrometheusClient

Result = list[tuple[dict[str, str], float]]
Payload = dict[str, Any]

HEALTH_CHECK_DAG = "fast2dev_health_check"
CICD_TEMPLATES = {"f2d-dbt-branch": "Branch", "f2d-dbt-pr": "Pull request", "f2d-dbt-main": "Main"}
PLATFORM_NAMESPACES = ("data-.*|global-.*|monitoring|vault|sso-keycloak|traefik-ingress|cert-manager|external-dns|"
                       "k8s-cleanup|pvc-autoscaler")


@dataclass(frozen=True)
class Tile:
    id: str
    title: str
    module: str
    compute: Callable[["Ctx"], Awaitable[Payload]]
    refresh: int = 60
    admin_only: bool = False
    size: str = "md"
    description: str = ""
    path: Optional[str] = None

    def meta(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "module": self.module, "size": self.size,
                "description": self.description, "path": self.path, "admin_only": self.admin_only}


def _metrics_tz():
    from app.services.platform_metrics import _tz

    return _tz()


@dataclass
class Ctx:
    prom: PrometheusClient
    now: datetime = field(default_factory=lambda: datetime.now(_metrics_tz()))

    @property
    def month_prefix(self) -> str:
        return self.now.strftime("%Y-%m")

    @property
    def month_days(self) -> str:
        return f'day=~"{self.month_prefix}-.*"'

    @property
    def month_window(self) -> str:
        start = self.now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return f"{max(int((self.now - start).total_seconds()), 300)}s"

    @property
    def today(self) -> str:
        return self.now.date().isoformat()


def ratio_status(value: Optional[float], good: float = 0.95, warn: float = 0.90) -> str:
    if value is None:
        return "unknown"
    if value >= good:
        return "ok"
    return "warn" if value >= warn else "bad"


def count_status(n: Optional[float], warn_at: float = 1, bad_at: Optional[float] = None) -> str:
    if n is None:
        return "unknown"
    if bad_at is not None and n >= bad_at:
        return "bad"
    return "warn" if n >= warn_at else "ok"


def worst(*statuses: str) -> str:
    order = ["bad", "warn", "ok", "unknown"]
    known = [s for s in statuses if s != "unknown"]
    return min(known, key=order.index) if known else "unknown"


def total(rows: Result) -> Optional[float]:
    return sum(v for _, v in rows) if rows else None


def ratio(num: Optional[float], den: Optional[float]) -> Optional[float]:
    if not den:
        return None
    return max(0.0, min(1.0, (num or 0) / den))


def stat(label: str, value: Any, unit: str = "", status: str = "") -> dict[str, Any]:
    return {"label": label, "value": value, "unit": unit, "status": status}


def row(label: str, value: Any, unit: str = "", status: str = "", hint: str = "") -> dict[str, Any]:
    return {"label": label, "value": value, "unit": unit, "status": status, "hint": hint}


def payload(status: str, value: Any, unit: str = "", caption: str = "", stats=None, series=None, rows=None,
            lanes=None) -> Payload:
    return {"status": status, "value": value, "unit": unit, "caption": caption,
            "stats": stats or [], "series": series or [], "rows": rows or [], "lanes": lanes or []}


LIST_LIMIT = 200
LANE_ORDER = {"failed": 0, "flowing": 1, "idle": 2, "stopped": 3}


def lane(label: str, kind: str, dest: str, rate: str, state: str, speed: float = 0.0) -> dict[str, Any]:
    """One lane in "Data in motion". state: flowing | idle | stopped | failed; speed: 0..1 for the animation."""
    return {"label": label, "kind": kind, "dest": dest, "rate": rate, "state": state, "speed": round(speed, 2)}


def by_day(rows: Result) -> dict[str, float]:
    out: dict[str, float] = {}
    for m, v in rows:
        if m.get("day"):
            out[m["day"]] = out.get(m["day"], 0) + v
    return out


def month_series(ctx: Ctx, num: dict[str, float], den: dict[str, float]) -> list[dict[str, Any]]:
    days = sorted(d for d in den if d.startswith(ctx.month_prefix))
    return [{"x": d, "y": round(100 * num.get(d, 0) / den[d], 1)} for d in days if den[d]]


async def replication(ctx: Ctx) -> Payload:
    r = await ctx.prom.query_many({
        "ok": f"sum by (day) (airbyte_daily_succeeded{{{ctx.month_days}}})",
        "failed": f"sum by (day) (airbyte_daily_failed{{{ctx.month_days}}})",
        "failed_1h": "sum(airbyte_sync_failed_last_1h)",
        "running": "sum(airbyte_running_jobs)",
        "connections": "count(airbyte_connection_info)",
    })
    ok, failed = by_day(r["ok"]), by_day(r["failed"])
    attempts = {d: ok.get(d, 0) + failed.get(d, 0) for d in set(ok) | set(failed)}
    n_ok, n_failed = sum(ok.values()), sum(failed.values())
    rate = ratio(n_ok, n_ok + n_failed)
    failed_1h = total(r["failed_1h"]) or 0
    today_failed = failed.get(ctx.today, 0)
    return payload(
        worst(ratio_status(rate), count_status(failed_1h, bad_at=1)),
        None if rate is None else round(rate * 100, 1), "%", "Sync success this month",
        stats=[stat("Syncs", int(n_ok + n_failed)), stat("Failed", int(n_failed), status=count_status(n_failed)),
               stat("Failed today", int(today_failed), status=count_status(today_failed, bad_at=1)),
               stat("Running now", int(total(r["running"]) or 0)), stat("Connections", int(total(r["connections"]) or 0))],
        series=month_series(ctx, ok, attempts),
    )


async def streaming(ctx: Ctx) -> Payload:
    running_ratio = ('sum(fast2dev_streaming_pipeline_info{desired_state="running", job_status="running"}) '
                     '/ sum(fast2dev_streaming_pipeline_info{desired_state="running"})')
    r = await ctx.prom.query_many({
        "uptime": f"avg_over_time(({running_ratio})[{ctx.month_window}:5m])",
        "interruptions": f"sum(changes(fast2dev_streaming_pipeline_has_error[{ctx.month_window}]))",
        "pipelines": "max by (pipeline, desired_state, job_status) (fast2dev_streaming_pipeline_info)",
        "rows_today": "sum(increase(fast2dev_streaming_rows_written[24h]))",
        "rate": "sum(fast2dev_streaming_rows_written_per_second)",
    })
    pipes = [m for m, _ in r["pipelines"]]
    wanted = [m for m in pipes if m.get("desired_state") == "running"]
    down = [m for m in wanted if m.get("job_status") != "running"]
    uptime = total(r["uptime"])
    interruptions = int(((total(r["interruptions"]) or 0) + 1) // 2)
    if not wanted:
        return payload("ok", None, "", "No pipeline is set to run",
                       stats=[stat("Pipelines", len(pipes))])
    return payload(
        worst(ratio_status(uptime, 0.99, 0.95), "bad" if down else "ok"),
        None if uptime is None else round(uptime * 100, 1), "%", "Pipelines running as intended this month",
        stats=[stat("Running", len(wanted) - len(down)), stat("Down now", len(down), status="bad" if down else "ok"),
               stat("Interruptions", interruptions, status=count_status(interruptions, 1, 5)),
               stat("Rows 24h", int(total(r["rows_today"]) or 0)), stat("Rows/s", round(total(r["rate"]) or 0, 1))],
        rows=[row(m["pipeline"], m.get("job_status"), status="bad") for m in down],
    )


async def dags(ctx: Ctx) -> Payload:
    sel = f'{ctx.month_days}, dag_id!="{HEALTH_CHECK_DAG}"'
    r = await ctx.prom.query_many({
        # Reliability is read from the frozen first-terminal outcome, so marking a failed run as
        # success in Airflow afterwards does not heal the month back to 100%.
        "ok": f'sum by (day) (fast2dev_airflow_dag_run_outcomes{{{sel}, outcome="success"}})',
        "failed": f'sum by (day) (fast2dev_airflow_dag_run_outcomes{{{sel}, outcome="failed"}})',
        "failed_now": f'max by (dag_id) (fast2dev_airflow_dag_last_run_state{{state="failed", dag_id!="{HEALTH_CHECK_DAG}"}})',
        "active": f'sum(fast2dev_airflow_dag_info{{paused="false", dag_id!="{HEALTH_CHECK_DAG}"}})',
        "import_errors": "max(fast2dev_airflow_import_errors)",
    })
    ok, failed = by_day(r["ok"]), by_day(r["failed"])
    runs = {d: ok.get(d, 0) + failed.get(d, 0) for d in set(ok) | set(failed)}
    n_ok, n_failed = sum(ok.values()), sum(failed.values())
    rate = ratio(n_ok, n_ok + n_failed)
    failing = sorted(m["dag_id"] for m, _ in r["failed_now"])
    import_errors = int(total(r["import_errors"]) or 0)
    return payload(
        worst(ratio_status(rate), "bad" if failing else "ok", "bad" if import_errors else "ok"),
        None if rate is None else round(rate * 100, 1), "%", "DAG run success this month",
        stats=[stat("Runs", int(n_ok + n_failed)), stat("Failed", int(n_failed), status=count_status(n_failed)),
               stat("Failing now", len(failing), status="bad" if failing else "ok"),
               stat("Active DAGs", int(total(r["active"]) or 0)),
               stat("Import errors", import_errors, status="bad" if import_errors else "ok")],
        series=month_series(ctx, ok, runs),
        rows=[row(d, "failed", status="bad") for d in failing[:5]],
    )


async def tasks(ctx: Ctx) -> Payload:
    excl = f'dag_id!="{HEALTH_CHECK_DAG}"'
    r = await ctx.prom.query_many({
        # Monthly success is read from the frozen first-terminal outcome, immune to a later mark-success.
        "states": f"sum by (outcome) (fast2dev_airflow_task_run_outcomes_month{{{excl}}})",
        "tries": f"sum(fast2dev_airflow_task_tries_month{{{excl}}})",
        "retried": f"sum(fast2dev_airflow_task_retried_24h{{{excl}}})",
        "failed_24h": f'sum(fast2dev_airflow_task_runs_24h{{{excl}, state=~"failed|upstream_failed"}})',
    })
    states = {m.get("outcome"): v for m, v in r["states"]}
    ok = states.get("success", 0)
    failed = states.get("failed", 0) + states.get("upstream_failed", 0)
    rate = ratio(ok, ok + failed)
    tries = total(r["tries"])
    first_time = ratio(ok, tries) if tries else None
    failed_24h = int(total(r["failed_24h"]) or 0)
    return payload(
        worst(ratio_status(rate), count_status(failed_24h, 1, 5)),
        None if rate is None else round(rate * 100, 1), "%", "Task success this month",
        stats=[stat("Overall incl. retries", None if first_time is None else round(first_time * 100, 1), "%",
                    ratio_status(first_time, 0.9, 0.8)),
               stat("Tasks", int(ok + failed)), stat("Failed", int(failed), status=count_status(failed)),
               stat("Failed 24h", failed_24h, status=count_status(failed_24h, 1, 5)),
               stat("Retried 24h", int(total(r["retried"]) or 0))],
    )


async def platform(ctx: Ctx) -> Payload:
    ns = f'namespace=~"{PLATFORM_NAMESPACES}"'
    by = "max by (namespace, deployment, statefulset)"
    have = f'{by} ({{__name__=~"kube_deployment_status_replicas_available|kube_statefulset_status_replicas_ready", {ns}}})'
    want = f'{by} ({{__name__=~"kube_deployment_spec_replicas|kube_statefulset_replicas", {ns}}})'
    ready = f"clamp_max(sum({have}) / sum({want}), 1)"
    r = await ctx.prom.query_many({
        "uptime": f"avg_over_time(({ready})[{ctx.month_window}:5m])",
        "degraded": f"clamp_max(sum by (namespace) ({have}) / sum by (namespace) ({want}), 1) < 1",
        "restarts": f"sum(max by (namespace, pod, container) (increase(kube_pod_container_status_restarts_total{{{ns}}}[24h])))",
        "nodes": 'sum(kube_node_status_condition{condition="Ready", status="true"})',
        "nodes_total": "count(kube_node_info)",
        "services": f'count(count by (namespace) ({{__name__=~"kube_deployment_spec_replicas|kube_statefulset_replicas", {ns}}}))',
    })
    uptime = total(r["uptime"])
    degraded = sorted(((m.get("namespace", ""), v) for m, v in r["degraded"]), key=lambda x: x[1])
    nodes, nodes_total = int(total(r["nodes"]) or 0), int(total(r["nodes_total"]) or 0)
    restarts = int(total(r["restarts"]) or 0)
    return payload(
        worst(ratio_status(uptime, 0.995, 0.98), "bad" if degraded else "ok", "bad" if nodes < nodes_total else "ok"),
        None if uptime is None else round(uptime * 100, 2), "%", "Service availability this month",
        stats=[stat("Services", int(total(r["services"]) or 0)),
               stat("Degraded now", len(degraded), status="bad" if degraded else "ok"),
               stat("Nodes ready", f"{nodes}/{nodes_total}", status="bad" if nodes < nodes_total else "ok"),
               stat("Restarts 24h", restarts, status=count_status(restarts, 5, 20))],
        rows=[row(n, round(v * 100), "%", "bad") for n, v in degraded[:5]],
    )


async def volume(ctx: Ctx) -> Payload:
    r = await ctx.prom.query_many({
        "bytes": f"sum by (day) (airbyte_daily_volume_bytes{{{ctx.month_days}}})",
        "rows": f"sum by (day) (airbyte_daily_volume_rows{{{ctx.month_days}}})",
        "seconds": f"sum by (day) (airbyte_daily_duration_total_seconds{{{ctx.month_days}}})",
        "stream_rows": f"sum(increase(fast2dev_streaming_rows_written[{ctx.month_window}]))",
    })
    b, rows_, secs = by_day(r["bytes"]), by_day(r["rows"]), by_day(r["seconds"])
    stream_rows = total(r["stream_rows"]) or 0
    return payload(
        "ok" if b else "unknown", sum(b.values()) if b else None, "bytes", "Data replicated this month",
        stats=[stat("Records", int(sum(rows_.values()) + stream_rows)),
               stat("Sync time", int(sum(secs.values())), "seconds"),
               stat("Today", int(b.get(ctx.today, 0)), "bytes"),
               stat("Records today", int(rows_.get(ctx.today, 0))),
               stat("Streamed records", int(stream_rows))],
        series=[{"x": d, "y": b[d]} for d in sorted(b)],
    )


async def _grafana_alerts() -> Optional[list[dict[str, Any]]]:
    token = settings.grafana_api_token.get_secret_value() if settings.grafana_api_token else None
    base = (settings.grafana_internal_url or settings.grafana_base_url or "").rstrip("/")
    if not token or not base:
        return None
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(f"{base}/api/prometheus/grafana/api/v1/alerts",
                                headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
    out = []
    for a in (resp.json().get("data") or {}).get("alerts") or []:
        state = (a.get("state") or "").lower()
        state = "firing" if state in ("alerting", "firing") else "pending" if state == "pending" else ""
        if state:
            out.append({"state": state, "labels": a.get("labels") or {}, "annotations": a.get("annotations") or {},
                        "since": a.get("activeAt") or "", "source": "Grafana"})
    return out


async def alerts(ctx: Ctx) -> Payload:
    """Firing alerts from both Grafana-managed rules and Prometheus rules (ALERTS)."""
    prom_rows = await ctx.prom.query("ALERTS")
    items = [{"state": m.get("alertstate", ""), "labels": m, "annotations": {}, "since": "", "source": "Prometheus"}
             for m, _ in prom_rows]
    try:
        grafana = await _grafana_alerts()
    except Exception:  # noqa: BLE001
        grafana = None
    items += grafana or []
    firing = [a for a in items if a["state"] == "firing"]
    pending = [a for a in items if a["state"] == "pending"]
    critical = [a for a in firing if a["labels"].get("severity") == "critical"]
    warning = [a for a in firing if a not in critical]

    def label(a: dict[str, Any]) -> str:
        lab = a["labels"]
        where = (lab.get("persistentvolumeclaim") or lab.get("namespace") or lab.get("dag_id") or lab.get("pipeline")
                 or lab.get("connection_name") or "")
        return f"{lab.get('alertname', 'alert')}{f' · {where}' if where else ''}"

    top = sorted(firing, key=lambda a: (0 if a in critical else 1, a["since"]))
    return payload(
        "bad" if critical else "warn" if warning else "ok", len(firing), "",
        "Alerts firing now" if firing else "No alerts firing",
        stats=[stat("Critical", len(critical), status="bad" if critical else "ok"),
               stat("Warning", len(warning), status="warn" if warning else "ok"),
               stat("Pending", len(pending)),
               stat("Grafana connected", "yes" if grafana is not None else "no",
                    status="" if grafana is not None else "warn")],
        rows=[row(label(a), a["labels"].get("severity", ""), status="bad" if a in critical else "warn",
                  hint=a["annotations"].get("summary") or a["source"]) for a in top[:6]],
    )


async def cicd(ctx: Ctx) -> Payload:
    r = await ctx.prom.query_many({
        "runs": f"sum by (template, phase) (fast2dev_cicd_runs{{{ctx.month_days}}})",
        "daily": f'sum by (day, phase) (fast2dev_cicd_runs{{{ctx.month_days}, phase=~"Succeeded|Failed|Error"}})',
        "running": 'sum(fast2dev_cicd_active{phase=~"Running|Pending"})',
    })
    per: dict[str, dict[str, float]] = {}
    for m, v in r["runs"]:
        group = CICD_TEMPLATES.get(m.get("template", ""))
        if group:
            bucket = per.setdefault(group, {})
            bucket[m.get("phase", "")] = bucket.get(m.get("phase", ""), 0) + v
    rows_, statuses, all_ok, all_n = [], [], 0.0, 0.0
    for group in dict.fromkeys(CICD_TEMPLATES.values()):
        p = per.get(group, {})
        ok = p.get("Succeeded", 0)
        n = ok + p.get("Failed", 0) + p.get("Error", 0)
        rate = ratio(ok, n)
        st = ratio_status(rate, 0.9, 0.75)
        statuses.append(st)
        all_ok, all_n = all_ok + ok, all_n + n
        rows_.append(row(group, None if rate is None else round(rate * 100), "%", st, f"{int(ok)} of {int(n)} runs passed"))
    days: dict[str, dict[str, float]] = {}
    for m, v in r["daily"]:
        days.setdefault(m.get("day", ""), {})[m.get("phase", "")] = v
    series = [{"x": d, "y": round(100 * v.get("Succeeded", 0) / max(sum(v.values()), 1), 1)} for d, v in sorted(days.items())]
    overall = ratio(all_ok, all_n)
    return payload(
        worst(*statuses) if all_n else "ok", None if overall is None else round(overall * 100, 1), "%",
        "CI runs passed this month" if all_n else "No CI runs this month",
        stats=[stat("Runs", int(all_n)), stat("Failed", int(all_n - all_ok), status=count_status(all_n - all_ok)),
               stat("Running now", int(total(r["running"]) or 0))],
        rows=rows_, series=series,
    )


TIMELINE_SECONDS = 24 * 3600


def ago(seconds: float) -> str:
    minutes = max(int(seconds // 60), 0)
    if minutes < 60:
        return f"{minutes} min ago" if minutes else "just now"
    return f"{minutes // 60} h ago"


async def sync_events(ctx: Ctx, start: float, end: float) -> dict[str, list[dict[str, Any]]]:
    """Finished syncs per connection in [start, end]: each new last-success timestamp is one
    successful sync at that time; each rise of the daily failure count is one failed sync."""
    ok_rows = await ctx.prom.query_range(
        "max by (connection_id) (airbyte_connection_last_success_timestamp_seconds)", start, end, "300")
    failed_rows = await ctx.prom.query_range(
        "sum by (connection_id) (airbyte_daily_failed)", start, end, "300")
    out: dict[str, list[dict[str, Any]]] = {}
    for m, points in ok_rows:
        seen = {v for _, v in points if start < v <= end}
        out.setdefault(m.get("connection_id", ""), []).extend({"at": v, "state": "ok"} for v in sorted(seen))
    for m, points in failed_rows:
        for (_, before), (t, after) in zip(points, points[1:]):
            if after > before:
                out.setdefault(m.get("connection_id", ""), []).append({"at": t, "state": "failed"})
    return out


async def flow(ctx: Ctx) -> Payload:
    r = await ctx.prom.query_many({
        "pipes": "max by (pipeline, desired_state, job_status, source, sink) (fast2dev_streaming_pipeline_info)",
        "rate": "sum by (pipeline) (fast2dev_streaming_rows_written_per_second)",
        "rows_24h": "sum(increase(fast2dev_streaming_rows_written[24h]))",
        "names": "max by (connection_id, connection_name, destination_name) (airbyte_connection_info)",
        "month_bytes": f"topk({LIST_LIMIT}, sum by (connection_id) (airbyte_daily_volume_bytes{{{ctx.month_days}}}))",
        "today_bytes": f'sum by (connection_id) (airbyte_daily_volume_bytes{{day="{ctx.today}"}})',
        "failed_today": f'sum by (connection_id) (airbyte_daily_failed{{day="{ctx.today}"}}) > 0',
        "running": "max by (connection_id) (airbyte_attempt_running) > 0",
        "bytes": f"sum(airbyte_daily_volume_bytes{{{ctx.month_days}}})",
        "rows": f"sum(airbyte_daily_volume_rows{{{ctx.month_days}}})",
    })
    lanes_: list[dict[str, Any]] = []
    rates = {m.get("pipeline"): v for m, v in r["rate"]}
    top_rate = max(rates.values(), default=0) or 1
    for m, _ in sorted(r["pipes"], key=lambda x: x[0].get("pipeline", "")):
        name, want, now = m.get("pipeline", ""), m.get("desired_state"), m.get("job_status")
        rate = rates.get(name, 0)
        if want == "running" and now != "running":
            state = "failed"
        elif want != "running":
            state = "stopped"
        else:
            state = "flowing" if rate > 0 else "idle"
        lanes_.append(lane(name, f"Streaming · {m.get('source', '')}".rstrip(" ·"), m.get("sink", "") or "warehouse",
                           f"{rate:.1f} rows/s" if state == "flowing" else {"failed": f"down ({now})", "stopped": "stopped"}.get(state, "no rows now"), state,
                           0.35 + 0.65 * rate / top_rate if state == "flowing" else 0))
    names = {m.get("connection_id"): (m.get("connection_name") or m.get("connection_id"), m.get("destination_name") or "")
             for m, _ in r["names"]}
    today = {m.get("connection_id"): v for m, v in r["today_bytes"]}
    failed = {m.get("connection_id") for m, _ in r["failed_today"]}
    running = {m.get("connection_id") for m, _ in r["running"]}
    end = ctx.now.timestamp()
    start = end - TIMELINE_SECONDS
    events = await sync_events(ctx, start, end)
    for m, v in sorted(r["month_bytes"], key=lambda x: -x[1]):
        cid = m.get("connection_id")
        label, dest = names.get(cid) or ("Removed connection", "")
        kind = "Replication" if cid in names else f"Replication · {str(cid)[:8]}"
        state = "failed" if cid in failed else "flowing" if cid in running else "idle"
        marks = list(events.get(cid, []))
        if state == "flowing":
            marks.append({"at": end, "state": "running"})
        last_ok = max((e["at"] for e in marks if e["state"] == "ok"), default=None)
        rate = ("syncing now" if state == "flowing" else "failed today" if state == "failed"
                else f"last sync {ago(end - last_ok)}" if last_ok else "no sync in 24 h")
        lanes_.append(lane(label, kind, dest or "warehouse", rate, state,
                           0.6 if state == "flowing" else 0.12 if state == "idle" else 0))
        lanes_[-1]["bytes_today"] = today.get(cid, 0)
        lanes_[-1]["timeline"] = {"start": start, "end": end, "events": sorted(marks, key=lambda e: e["at"])}
    lanes_.sort(key=lambda l: LANE_ORDER.get(l["state"], len(LANE_ORDER)))
    live_rate = sum(rates.values())
    status = "bad" if any(l["state"] == "failed" for l in lanes_) else "ok" if lanes_ else "unknown"
    return payload(
        status, live_rate, "rows/s", "Live streaming rate",
        stats=[stat("Moved this month", total(r["bytes"]) or 0, "bytes"),
               stat("Replicated records", int(total(r["rows"]) or 0)),
               stat("Streamed 24 h", int(total(r["rows_24h"]) or 0)),
               stat("Live rows/s", round(live_rate, 1))],
        lanes=lanes_,
    )


async def slow_tasks(ctx: Ctx) -> Payload:
    r = await ctx.prom.query(
        f'topk({LIST_LIMIT}, max by (dag_id, task_id) (fast2dev_airflow_task_duration_seconds_24h{{stat="max", dag_id!="{HEALTH_CHECK_DAG}"}}))')
    items = sorted(r, key=lambda x: -x[1])
    return payload("ok" if items else "unknown", items[0][1] if items else None, "seconds",
                   "Longest task in the last 24 h",
                   rows=[row(f"{m.get('dag_id')} · {m.get('task_id')}", round(v), "seconds") for m, v in items])


async def replication_top(ctx: Ctx) -> Payload:
    r = await ctx.prom.query_many({
        "names": "max by (connection_id, connection_name) (airbyte_connection_info)",
        "seconds": f"topk({LIST_LIMIT}, sum by (connection_id) (airbyte_daily_duration_total_seconds{{{ctx.month_days}}}))",
        "bytes": f"topk({LIST_LIMIT}, sum by (connection_id) (airbyte_daily_volume_bytes{{{ctx.month_days}}}))",
    })
    names = {m.get("connection_id"): m.get("connection_name") or m.get("connection_id") for m, _ in r["names"]}
    slow = sorted(r["seconds"], key=lambda x: -x[1])
    big = sorted(r["bytes"], key=lambda x: -x[1])
    rows_ = ([row(names.get(m.get("connection_id"), m.get("connection_id", "")), v, "seconds", hint="slowest")
              for m, v in slow] +
             [row(names.get(m.get("connection_id"), m.get("connection_id", "")), v, "bytes", hint="largest")
              for m, v in big])
    return payload("ok" if rows_ else "unknown", None, "", "This month", rows=rows_)


async def usage(ctx: Ctx) -> Payload:
    r = await ctx.prom.query_many({
        "active": "max by (period) (fast2dev_users_active)",
        "users": "max(fast2dev_users)",
        "modeling": "sum(jupyterhub_running_servers)",
        "bi": 'sum(increase(superset_DashboardRestApi_get_success[24h]))',
    })
    bi = [stat("BI dashboard views 24h", int(total(r["bi"]) or 0))] if settings.analysis_enabled else []
    active = {m.get("period"): int(v) for m, v in r["active"]}
    from app.services.presence import online_count

    return payload(
        "ok", await online_count(), "", "Signed in now",
        stats=[stat("Active 24h", active.get("24h", 0)), stat("Active 7d", active.get("7d", 0)),
               stat("Active 30d", active.get("30d", 0)), stat("Users", int(total(r["users"]) or 0)),
               stat("Data Modeling now", int(total(r["modeling"]) or 0))] + bi,
    )


async def quality(ctx: Ctx) -> Payload:
    r = await ctx.prom.query_many({
        "alerts": "sum(fast2dev_f2dq_alerts)",
        "drift": "sum(fast2dev_f2dq_schema_drift)",
        "tests": "sum(fast2dev_f2dq_tests)",
        "failed_projects": 'count(fast2dev_f2dq_project_info{last_status=~"failed|error"})',
        "projects": "count(fast2dev_f2dq_project_info)",
        "models": "sum(fast2dev_f2dc_models)",
    })
    alerts_n = int(total(r["alerts"]) or 0)
    failed = int(total(r["failed_projects"]) or 0)
    return payload(
        worst(count_status(alerts_n, 1, 10), "bad" if failed else "ok"), alerts_n, "", "Open data quality alerts",
        stats=[stat("Projects", int(total(r["projects"]) or 0)),
               stat("Runs failed", failed, status="bad" if failed else "ok"),
               stat("Tests", int(total(r["tests"]) or 0)), stat("Schema changes", int(total(r["drift"]) or 0)),
               stat("Catalog models", int(total(r["models"]) or 0))],
    )


TILES: list[Tile] = [
    Tile("alerts", "Needs attention now", "monitoring", alerts, 30, size="attention", path="/data-platform-monitoring",
         description="Grafana and Prometheus alerts firing right now."),
    Tile("platform", "Platform", "monitoring", platform, 120, size="kpi", path="/data-platform-monitoring",
         description="Availability of every platform service this month."),
    Tile("replication", "Data Replication", "replication", replication, 60, size="kpi", path="/data-replication",
         description="Monthly sync success, failures today and running jobs."),
    Tile("streaming", "Streaming", "streaming", streaming, 30, size="kpi", path="/data-streaming",
         description="Monthly running ratio, interruptions and pipelines down now."),
    Tile("dags", "Orchestration", "orchestration", dags, 60, size="kpi", path="/data-orchestration",
         description=f"Monthly DAG run success without {HEALTH_CHECK_DAG}."),
    Tile("tasks", "Tasks", "orchestration", tasks, 120, size="kpi", path="/data-orchestration",
         description="Monthly task success, and overall success counting retries."),
    Tile("flow", "Data in motion", "replication", flow, 30, size="full", path="/data-replication",
         description="Every pipeline and busy connection, live."),
    Tile("volume", "Data moved this month", "replication", volume, 300, size="md", path="/data-replication",
         description="Bytes, records and sync time this month."),
    Tile("cicd", "CI/CD this month", "workflows", cicd, 120, size="md", path="/data-platform-workflows",
         description="Branch, pull request (with E2E) and main run success this month."),
    Tile("slow_tasks", "Slowest DAG tasks", "orchestration", slow_tasks, 300, size="md", path="/data-orchestration",
         description="Longest task runs in the last 24 hours."),
    Tile("replication_top", "Replication leaders", "replication", replication_top, 300, size="md", path="/data-replication",
         description="Slowest connections and largest transfers this month."),
    Tile("usage", "People on the platform", "home", usage, 30, size="md", admin_only=True,
         description="People signed in now, active users and Data Modeling sessions."),
    Tile("quality", "Data quality", "quality", quality, 120, size="md", path="/f2dq",
         description="Quality alerts, failed runs, schema changes and catalog size."),
]
BY_ID: dict[str, Tile] = {t.id: t for t in TILES}
DEFAULT_ORDER: list[str] = [t.id for t in TILES]
