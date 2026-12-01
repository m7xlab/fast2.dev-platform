"""Keeps the stored CI/CD workflow runs current.

One cycle lists the Workflow objects that are not archived yet, reads the Argo workflow archive
from the last read on, stores both, loads or repairs the archive history one day at a time and
expires old rows. Every step stops at the cycle budget and continues next cycle.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Optional

import httpx

from app.models.metric_facts import CicdWorkflowFact
from app.services import platform_metrics as pm
from app.services.metric_facts import store

ARCHIVE_OVERLAP_SECONDS = 600
MISSING_GRACE_SECONDS = 86400
ARCHIVE_PAGE = 200
LIVE_PAGE = 200
ARCHIVE_TS = "%Y-%m-%dT%H:%M:%SZ"
SLICE_SECONDS = 86400
RECONCILE_INTERVAL_SECONDS = 86400
SYNC_BUDGET_SECONDS = 45
SYNC_HARD_CAP_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 15
RETENTION_DAYS = store.RETENTION_DAYS
STALE_AFTER_SECONDS = store.STALE_AFTER_SECONDS
UPSERT_CHUNK = store.UPSERT_CHUNK
DELETE_BATCH = store.DELETE_BATCH

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
LIVE_SELECTOR = "workflows.argoproj.io/workflow-archiving-status!=Archived"
TEMPLATE_LABEL = "workflows.argoproj.io/workflow-template"
SOURCE = "cicd_workflows"
HISTORY = "cicd_workflows_history"

logger = pm.logger
_TABLE = CicdWorkflowFact.__table__


@dataclass
class SyncResult:
    active: list[tuple[list[str], float]]
    backlog: bool


@dataclass
class _Cycle:
    now: datetime
    deadline: float
    calls: int = 0
    live: int = 0
    archived: int = 0
    archive: str = "off"
    upserted: int = 0
    missing: int = 0
    expired_rows: int = 0
    slice: Optional[int] = None
    lower: Optional[datetime] = None
    headers: dict[str, str] = field(default_factory=dict)
    live_uids: frozenset = frozenset()

    def expired(self) -> bool:
        return time.monotonic() >= self.deadline


def _settings():
    from app.config import settings

    return settings


def _token() -> Optional[str]:
    path = os.path.join(SA_DIR, "token")
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return fh.read().strip()


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, verify=os.path.join(SA_DIR, "ca.crt"))


def workflow_row(wf: dict, now: datetime) -> Optional[dict[str, Any]]:
    """One Workflow object as a fact row, or None when it has no start time or is outside the window."""
    meta, spec, status = wf.get("metadata") or {}, wf.get("spec") or {}, wf.get("status") or {}
    started = store.utc(status.get("startedAt") or meta.get("creationTimestamp"))
    if started is None or started < now - timedelta(days=RETENTION_DAYS):
        return None
    finished = store.utc(status.get("finishedAt"))
    return {"uid": meta.get("uid"), "name": meta.get("name") or "",
            "template": ((spec.get("workflowTemplateRef") or {}).get("name")
                         or (meta.get("labels") or {}).get(TEMPLATE_LABEL) or "adhoc"),
            "phase": status.get("phase") or "Pending", "started_at": started, "finished_at": finished,
            "run_seconds": store._seconds(started, finished), "missing_since": None, "synced_at": now}


def prepare(workflows: Iterable[dict], now: datetime) -> dict[str, dict[str, Any]]:
    """Rows by uid, the last one winning; workflows that do not fit the columns are left out."""
    rows: dict[str, dict[str, Any]] = {}
    for wf in workflows:
        row = workflow_row(wf, now)
        if row is not None and store._fits(_TABLE, row):
            rows[row["uid"]] = row
    return rows


def _active(live: list[dict]) -> list[tuple[list[str], float]]:
    counts: dict[str, int] = {}
    for wf in live:
        phase = (wf.get("status") or {}).get("phase") or "Pending"
        if phase in store.UNFINISHED_PHASES:
            counts[phase] = counts.get(phase, 0) + 1
    return [([phase], n) for phase, n in counts.items()]


async def _live(cycle: _Cycle, client: httpx.AsyncClient) -> Optional[list[dict]]:
    """Workflow objects that are not archived yet. None when the API refuses or has no such resource."""
    settings = _settings()
    host = os.getenv("KUBERNETES_SERVICE_HOST", "kubernetes.default.svc")
    port = os.getenv("KUBERNETES_SERVICE_PORT", "443")
    url = f"https://{host}:{port}/apis/argoproj.io/v1alpha1/namespaces/{settings.cicd_namespace}/workflows"
    items: list[dict] = []
    cont = ""
    while True:
        if cycle.expired():
            raise RuntimeError("cicd: the workflow list did not finish inside the cycle budget")
        params = {"labelSelector": LIVE_SELECTOR, "limit": str(LIVE_PAGE)}
        if cont:
            params["continue"] = cont
        cycle.calls += 1
        resp = await client.get(url, params=params, headers=cycle.headers)
        if resp.status_code in (403, 404):
            return None
        resp.raise_for_status()
        body = resp.json()
        items.extend(body.get("items") or [])
        cont = (body.get("metadata") or {}).get("continue") or ""
        if not cont:
            return items


async def _archive(cycle: _Cycle, client: httpx.AsyncClient, selector: str) -> Optional[list[dict]]:
    """Every archived workflow the selector matches, or None when the read failed or ran out of budget."""
    settings = _settings()
    url = f"{settings.argo_server_url.rstrip('/')}/api/v1/archived-workflows"
    items: list[dict] = []
    cont = ""
    try:
        while True:
            if cycle.expired():
                logger.warning("cicd: archive read stopped at the cycle budget")
                return None
            params = {"namespace": settings.cicd_namespace, "listOptions.limit": str(ARCHIVE_PAGE),
                      "listOptions.fieldSelector": selector}
            if cont:
                params["listOptions.continue"] = cont
            cycle.calls += 1
            resp = await client.get(url, params=params, headers=cycle.headers)
            if resp.status_code != 200:
                logger.warning("cicd: archive read returned %s", resp.status_code)
                return None
            body = resp.json()
            page = body.get("items") or []
            items.extend(page)
            cont = (body.get("metadata") or {}).get("continue") or ""
            if not cont or not page:
                return items
    except Exception as exc:  # noqa: BLE001
        logger.warning("cicd: archive read failed: %r", exc)
        return None


def _archive_bounds(session, now: datetime) -> tuple[datetime, bool]:
    """Lower bound of the archive read, and whether the last good read is too old to trust the overlap."""
    watermark = store.load_state(session, SOURCE).watermark
    day_ago = now - timedelta(seconds=RECONCILE_INTERVAL_SECONDS)
    stale = watermark is not None and watermark < day_ago
    base = day_ago if stale else (watermark or now)
    pinned = store.oldest_unfinished_workflow(session)
    lower = min(base, pinned or base) - timedelta(seconds=ARCHIVE_OVERLAP_SECONDS)
    return max(lower, now - timedelta(days=RETENTION_DAYS)), stale


async def _history(cycle: _Cycle, client: httpx.AsyncClient) -> bool:
    """Load or repair the archive history one day slice at a time, newest first.

    True when this cycle finished at least one slice and the first load still has slices left.
    """
    now = cycle.now
    if not _settings().argo_server_url:
        await store.run(lambda session: store.save_state(session, HISTORY, initial_done=True, pass_started_at=None,
                                                         slice_index=None))
        return False
    interval = timedelta(seconds=RECONCILE_INTERVAL_SECONDS)
    state = await store.run(store.load_state, HISTORY)
    if state.pass_started_at is not None and now - state.pass_started_at > interval:
        state = await store.run(lambda session: store.save_state(session, HISTORY, pass_started_at=None,
                                                                 slice_index=None))
    if state.pass_started_at is None:
        due = (not state.initial_done or state.requested or state.last_success_at is None
               or now - state.last_success_at > interval)
        if not due:
            return False
        state = await store.run(lambda session: store.save_state(session, HISTORY, pass_started_at=now,
                                                                 slice_index=0))
    advanced = False
    while state.pass_started_at is not None and not cycle.expired():
        cycle.slice = state.slice_index
        upper = state.pass_started_at - timedelta(seconds=SLICE_SECONDS * state.slice_index)
        lower = upper - timedelta(seconds=SLICE_SECONDS + 1)
        selector = f"spec.startedAt>{lower.strftime(ARCHIVE_TS)},spec.startedAt<{upper.strftime(ARCHIVE_TS)}"
        items = await _archive(cycle, client, selector)
        if items is None:
            break
        rows = [row for uid, row in prepare(items, now).items() if uid not in cycle.live_uids]
        state, upserted = await store.run(_finish_slice, rows, now)
        cycle.archived += len(items)
        cycle.upserted += upserted
        advanced = True
    return advanced and not state.initial_done


def _finish_slice(session, rows: list[dict[str, Any]], now: datetime):
    upserted = store.upsert_facts(session, CicdWorkflowFact, rows, changed_only=False)
    index = store.load_state(session, HISTORY).slice_index + 1
    if index < RETENTION_DAYS:
        return store.save_state(session, HISTORY, slice_index=index), upserted
    return store.save_state(session, HISTORY, initial_done=True, last_success_at=now, requested=False,
                            pass_started_at=None, slice_index=None), upserted


async def _cleanup(cycle: _Cycle) -> None:
    now = cycle.now
    for condition in (_TABLE.c.missing_since <= now - timedelta(seconds=MISSING_GRACE_SECONDS),
                      _TABLE.c.started_at < now - timedelta(days=RETENTION_DAYS)):
        while not cycle.expired():
            batch = await store.run(store.delete_batch, CicdWorkflowFact, condition)
            cycle.expired_rows += batch
            if batch < DELETE_BATCH:
                break


async def sync(now: datetime) -> Optional[SyncResult]:
    """Run one cycle. None when there is no service account or the cluster does not serve Workflows.

    Raises on a Kubernetes or database error. An archive error is logged and leaves the archive
    watermark where it was, so the next good read covers the gap.
    """
    now = store.utc(now)
    token = _token()
    if token is None:
        return None
    started = time.monotonic()
    cycle = _Cycle(now, started + SYNC_BUDGET_SECONDS, headers={"Authorization": f"Bearer {token}"})
    archive_on = bool(_settings().argo_server_url)
    try:
        async with _client() as client:
            live = await _live(cycle, client)
            if live is None:
                return None
            cycle.live = len(live)
            cycle.live_uids = frozenset((wf.get("metadata") or {}).get("uid") for wf in live)
            archived: Optional[list[dict]] = []
            stale = False
            if archive_on:
                cycle.lower, stale = await store.run(_archive_bounds, now)
                archived = await _archive(cycle, client, f"spec.startedAt>{cycle.lower.strftime(ARCHIVE_TS)}")
                cycle.archive = "failed" if archived is None else "ok"
                cycle.archived = len(archived or [])
            rows = prepare([*(archived or []), *live], now)

            def write(session) -> tuple[int, int]:
                upserted = store.upsert_facts(session, CicdWorkflowFact, rows.values(), changed_only=True)
                missing = store.mark_workflows_missing(session, now)
                if cycle.archive != "failed":
                    store.save_state(session, SOURCE, watermark=now, last_success_at=now)
                if stale:
                    store.save_state(session, HISTORY, requested=True)
                return upserted, missing

            cycle.upserted, cycle.missing = await store.run(write)
            backlog = await _history(cycle, client)
        await _cleanup(cycle)
        return SyncResult(active=_active(live), backlog=backlog)
    finally:
        logger.info(
            "facts sync source=cicd_workflows live=%d archived=%d archive=%s calls=%d upserted=%d missing=%d "
            "expired=%d slice=%s lower=%s seconds=%.2f",
            cycle.live, cycle.archived, cycle.archive, cycle.calls, cycle.upserted, cycle.missing,
            cycle.expired_rows, "-" if cycle.slice is None else cycle.slice,
            cycle.lower.strftime(ARCHIVE_TS) if cycle.lower else "-", time.monotonic() - started)
