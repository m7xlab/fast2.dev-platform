"""F2DQ (Fast2Dev Data Quality) router.

The engine at ``app.f2dq_engine`` reads the dbt manifest directly and
emits the JSON artefacts the SPA consumes. This router serves those
artefacts; nothing here calls into the ``analytics-python`` SDK.

Read-through cache: the JSON fetch endpoints
(``/overview``, ``/tests``, ``/samples``, ``/monitored``, ``/manifest``)
and the themed HTML view (``/view``) are served from the
:mod:`app.f2dq_engine.cache` module. Manual regeneration
(``POST /regenerate`` and ``POST /generate``) invalidates the project's
cache keys and writes the fresh artefacts back via write-through.

RBAC: ``DATA_QUALITY`` group for reads (all three app roles —
Administrators / Users / Viewers); run triggers (``POST /regenerate``,
``POST /generate``, legacy ``POST .../run``) require the
Administrators or Users role (``require_can_run``); destructive
endpoints (``PATCH /settings``, ``DELETE /projects/{name}``,
``POST /scan``, ``POST /scan-all``) additionally require the admin
role.

Enrollment: a project appears in ``GET /projects`` only when its dbt
directory has a truthy ``DATA_QUALITY`` flag in
``dbt_airflow_variables.yml`` (see ``app.services.quality.eligibility``).
Listing never runs dbt or generate — artefacts come from CI/CD or
explicit ``POST /regenerate``.

End-points:

  GET    /api/f2dq/projects                                     list w/ summary (enrolled only)
  GET    /api/f2dq/projects/{name}                              meta + summary
  GET    /api/f2dq/projects/{name}/overview                     serve overview.json  (cache)
  GET    /api/f2dq/projects/{name}/tests                        tests_history.json    (cache)
  GET    /api/f2dq/projects/{name}/samples                      table_samples.json   (cache)
  GET    /api/f2dq/projects/{name}/monitored                    monitored.json       (cache)
  GET    /api/f2dq/projects/{name}/manifest                     dbt_manifest.json    (cache)
  GET    /api/f2dq/projects/{name}/regen-status                 in-memory status
  POST   /api/f2dq/projects/{name}/regenerate                   trigger regen (runner; cache invalidate + write-through)
  POST   /api/f2dq/projects/{name}/generate                     trigger regen (engine in-process; cache invalidate + write-through)
  GET    /api/f2dq/engine/status                                 engine health probe + cache counters
  PATCH  /api/f2dq/projects/{name}/settings                     cron / enabled
  DELETE /api/f2dq/projects/{name}                              unenroll (registry + optional reports)
  POST   /api/f2dq/projects/{name}/scan                         force rescan
  POST   /api/f2dq/scan-all                                     wholesale rescan

Legacy shims (also reachable under /api/quality/* via quality.py re-export):

  GET    /api/f2dq/alerts                 flattened alerts across projects
  GET    /api/f2dq/runs                   recent f2dq runs
  POST   /api/f2dq/projects/{id}/run      trigger regen (deprecated path)
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.db import SessionLocal
from app.deps import Principal, require_admin, require_can_run, require_group
from app.models.quality import QualityProject, QualityRun
from app.security.rbac_map import DATA_QUALITY_GROUP
from app.services.quality.registry import (
    REPORT_FILES,
    ProjectSummary,
    get_registry,
    reports_dir,
)
from app.services.quality.runner import RunStatus, get_runner
from app.services.quality.scheduler import (
    _validate_cron,
    install_cron_jobs,
    reschedule_job,
)
from app.services.shared.render import render_f2dq_page
from app.f2dq_engine.cache import (
    HTML_ARTEFACT,
    REPORT_ARTEFACTS,
    get_cache as _get_cache,
)

logger = logging.getLogger("control_plane.f2dq.router")
router = APIRouter(prefix="/api/f2dq", tags=["f2dq"])

TABLE_SAMPLES_DISABLED: dict[str, Any] = {
    "samples": [],
    "disabled": True,
    "message": "Disabled by Administrator",
}


class GenerateWindowBody(BaseModel):
    """Optional export window for ``/regenerate`` and ``/generate``.

    Accepts both the Settings Timeline names (``start_date`` /
    ``end_date`` / ``interval``) and the dbt-vars aliases
    (``time_window_start`` / ``time_window_end``).
    """

    start_date: Optional[str] = None
    end_date: Optional[str] = None
    interval: Optional[str] = Field(default=None, description="e.g. days:1")
    time_window_start: Optional[str] = None
    time_window_end: Optional[str] = None

    def resolved(self) -> dict[str, Optional[str]]:
        """Bounded window (current month by default); 422 when invalid or too wide."""
        from app.f2dq_engine.generate import (
            DEFAULT_INTERVAL,
            WindowError,
            resolve_window,
        )

        try:
            start, end = resolve_window(
                self.start_date or self.time_window_start,
                self.end_date or self.time_window_end,
            )
        except WindowError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        interval = self.interval or DEFAULT_INTERVAL
        if interval not in ("days:1", "hours:1"):
            raise HTTPException(status_code=422, detail=f"interval must be days:1 or hours:1, got {interval!r}")
        return {
            "start_date": start,
            "end_date": end,
            "interval": interval,
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Maps each JSON artefact file written by the engine to its cache key
# stem. The file names are stable — see ``REPORT_FILES`` above and
# ``app/f2dq_engine/generate.py:_atomic_write`` calls.
#
# ``tables_index.json`` (F5 perf rewrite) is added so the
# write-through path covers every JSON artefact the engine produces
# the SPA hot-reads, not just the seven historical ones. Without
# ``tables_index`` here, the SPA's TablesPage hit disk on every
# render (the per-project picker shows row count for 200+ models,
# which is the main hot path). ``metadata.json`` is intentionally
# NOT in this map — it's a tiny per-run metadata file that the
# engine writes but the SPA never reads on the hot path; caching
# it would just add an L2 round-trip on every regen.
_FILENAME_TO_ARTEFACT: dict[str, str] = {
    "overview.json": "overview",
    "tests_history.json": "tests_history",
    "table_samples.json": "table_samples",
    "monitored.json": "monitored",
    "dbt_manifest.json": "dbt_manifest",
    "alerts.json": "alerts",
    "schema_changes.json": "schema_changes",
    "tables_index.json": "tables_index",
    "metadata.json": "metadata",
}


def _report_payload(name: str, filename: str) -> dict[str, Any]:
    """Read ``/data/reports/<name>/<filename>`` and return it as JSON.

    Returns ``HTTPException(404)`` if the file is missing - the SPA uses
    404 to render a "regenerate to populate" empty state.

    This is the disk-fallback path. The cache-aware wrappers
    (:func:`_cached_report_payload`) check the cache first and only
    call down here on a cold miss. Reads NEVER trigger generation.
    """
    if filename not in REPORT_FILES:
        raise HTTPException(status_code=400, detail=f"unknown report file: {filename}")
    path = reports_dir(name) / filename
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"no {filename} for f2dq project {name!r}; run a regenerate first",
        )
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("could not parse %s: %s", path, exc)
        raise HTTPException(
            status_code=500,
            detail=f"could not parse {filename}: {exc}",
        ) from exc


def _cached_report_payload(
    name: str,
    filename: str,
    *,
    warmup: bool = False,
) -> dict[str, Any]:
    """Cache-aware version of :func:`_report_payload`.

    1. Check the L2 cache (via L1 wrapper) for the matching key. On HIT,
       return the cached payload immediately.
    2. On MISS, fall through to disk via :func:`_report_payload`.
       If ``warmup=True``, write the disk payload back into the cache
       so the NEXT read is a HIT. Reads by default never warm the
       cache — only manual regen does. The ``warmup`` flag exists for
       operators who want first-hit warming (e.g. an external health
       check that probes every artefact once after a deploy).
    """
    artefact = _FILENAME_TO_ARTEFACT.get(filename)
    if artefact is None:
        # Unknown file — fall through to disk to preserve the original
        # 400 behaviour.
        return _report_payload(name, filename)

    cache = _get_cache()
    cached = cache.get_report(name, artefact)
    if cached is not None:
        return cached
    # Cold miss — read from disk. ``_report_payload`` raises 404 if
    # the file is missing, which we propagate so the SPA's empty state
    # still renders correctly.
    payload = _report_payload(name, filename)
    if warmup:
        cache.set_report(name, artefact, payload)
    return payload


def _write_through_project(name: str, *, cache: F2dqCache) -> list[str]:
    """Cache every JSON artefact on disk for ``name``.

    Called by ``/regenerate`` and ``/generate`` after a successful run.
    Reads the files from disk (not the in-memory ``GenerateResult``)
    so the cache content is byte-identical to what subsequent reads
    would serve from disk. Missing files (e.g. ``metadata.json`` for a
    failed run) are skipped silently.

    Returns the sorted list of file names that were successfully
    cached — surfaced in the regenerate response payload.
    """
    cached: list[str] = []
    project_dir = reports_dir(name)
    for filename, artefact in _FILENAME_TO_ARTEFACT.items():
        path = project_dir / filename
        if not path.exists():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:  # noqa: BLE001
            logger.warning(
                "f2dq.cache.write_skip project=%s artefact=%s err=%s",
                name, artefact, exc,
            )
            continue
        try:
            cache.set_report(name, artefact, payload)
            cached.append(filename)
        except Exception as exc:  # noqa: BLE001
            # set_report never raises, but guard anyway.
            logger.warning(
                "f2dq.cache.write_fail project=%s artefact=%s err=%s",
                name, artefact, exc,
            )
    return cached


# ---------------------------------------------------------------------------
# LIST + META
# ---------------------------------------------------------------------------

@router.get("/projects")
async def list_projects(
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> JSONResponse:
    """List every registered f2dq project with last-run summary + alert counts.

    The response is wrapped in a ``JSONResponse`` with
    ``Cache-Control: no-cache, no-store, must-revalidate`` so an
    intermediate proxy (or a browser doing a soft reload) can never
    serve a stale "1 alerts / 615 drift / 166 tests" card after a
    fresh run. The list is cheap (only the five summary JSON
    artefacts), so there's no reason to cache it.
    """
    summaries: list[ProjectSummary] = await get_registry().list_projects()
    return JSONResponse(
        content=[s.to_dict() for s in summaries],
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@router.get("/projects/{name}")
async def get_project(
    name: str,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> JSONResponse:
    """Return the meta + freshness summary for one project, 404 if missing.

    Same no-cache headers as ``list_projects`` so the SPA
    never observes a stale alert/drift/test count from an upstream
    cache after a successful regen.
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"f2dq project {name!r} not registered")
    return JSONResponse(
        content=summary,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


# ---------------------------------------------------------------------------
# JSON report fetchers
# ---------------------------------------------------------------------------
#
# Each handler now goes through ``_cached_report_payload`` which checks
# the L2 cache (via L1 wrapper) first. Reads NEVER trigger generation
# — they only fill the cache when ``warmup=1`` is set or a manual
# ``POST /regenerate`` (or ``POST /generate``) has produced the artefact.
# ---------------------------------------------------------------------------


def _optional_warmup(warmup: int | None) -> bool:
    """Accept both ``warmup=1`` and ``warmup=true`` from the SPA."""
    if warmup is None:
        return False
    return str(warmup).lower() in {"1", "true", "yes"}


# QA fix — artefact JSON must never be cached by the browser or an
# intermediate proxy. Without explicit headers the SPA kept serving a
# stale tests_history / alerts payload after a successful regen (the
# "card says 3, tab shows 1" class of count mismatches). Same headers
# as the ``/projects`` endpoints.
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _no_cache_json(payload: Any) -> JSONResponse:
    return JSONResponse(content=payload, headers=dict(_NO_CACHE_HEADERS))


async def _cached_report_payload_async(
    name: str,
    filename: str,
    *,
    warmup: bool = False,
) -> Any:
    """Serve one cached artefact with no-cache headers.

    Offloads sync disk/Valkey + JSON parse off the event loop — multi-MB
    artefacts (overview / dbt_manifest) must not stall every concurrent
    homepage request on the single uvicorn worker.

    QA fix — the payload is wrapped in a ``JSONResponse`` carrying
    ``Cache-Control: no-cache, no-store, must-revalidate`` (see
    ``_no_cache_json``) so the browser / proxy never serves a stale
    artefact after a successful regen. All report GETs funnel through
    here, so one wrapper covers every artefact endpoint.
    """
    payload = await asyncio.to_thread(
        _cached_report_payload, name, filename, warmup=warmup,
    )
    return _no_cache_json(payload)


@router.get("/projects/{name}/overview")
async def get_overview(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    return await _cached_report_payload_async(
        name, "overview.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/tests")
async def get_tests(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    return await _cached_report_payload_async(
        name, "tests_history.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/samples")
async def get_samples(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    if not await get_registry().table_samples_enabled(name):
        return _no_cache_json(TABLE_SAMPLES_DISABLED)
    return await _cached_report_payload_async(
        name, "table_samples.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/monitored")
async def get_monitored(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    return await _cached_report_payload_async(
        name, "monitored.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/manifest")
@router.get("/projects/{name}/dbt_manifest")
async def get_manifest(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    return await _cached_report_payload_async(
        name, "dbt_manifest.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/tests_history")
async def get_tests_history(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    return await _cached_report_payload_async(
        name, "tests_history.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/table_samples")
async def get_table_samples(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    if not await get_registry().table_samples_enabled(name):
        return _no_cache_json(TABLE_SAMPLES_DISABLED)
    return await _cached_report_payload_async(
        name, "table_samples.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/metadata")
async def get_metadata(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    return await _cached_report_payload_async(
        name, "metadata.json", warmup=_optional_warmup(warmup),
    )


# ---------------------------------------------------------------------------
# F5 — TABLES INDEX (pre-aggregated, ~30 KB even for 200-model projects)
# ---------------------------------------------------------------------------
# The SPA's TablesPage reads this first; the full overview.json is
# only fetched when the operator drills into a single model. This is
# the heart of the F5 perf rewrite for projects with 200+ models.

@router.get("/projects/{name}/tables_index")
async def get_tables_index(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    """Return ``tables_index.json`` (one row per model)."""
    return await _cached_report_payload_async(
        name, "tables_index.json", warmup=_optional_warmup(warmup),
    )


# ---------------------------------------------------------------------------
# REGENERATION STATUS + TRIGGERS
# ---------------------------------------------------------------------------

@router.get("/projects/{name}/regen-status")
async def regen_status(
    name: str,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> dict[str, Any]:
    """In-memory mirror of the f2dq runner state. Polled by the SPA every 2s."""
    return get_runner().get_status(name).to_dict()


@router.post("/projects/{name}/regenerate")
async def regenerate(
    name: str,
    body: Optional[GenerateWindowBody] = None,
    _p: Principal = Depends(require_can_run),
) -> dict[str, Any]:
    """Kick off an f2dq regeneration. Blocks until the run finishes (manual triggers).

    The SPA can also poll ``/regen-status`` while it waits; both paths
    show the same ``state`` / ``error`` / ``run_id``.

    Delegates to the in-process ``app.f2dq_engine.generate``
    runner.

    Invalidates the project's cache keys BEFORE the run starts
    and writes the fresh artefacts back via write-through once the run
    finishes. Reads during the run will fall through to disk via the
    404 path until the write-through completes.

    Exception safety. The runner's ``ThreadPoolExecutor``
    future can raise any exception raised by ``_run_blocking()``
    (including bugs in the in-process engine, a missing warehouse
    credential, or a transient DB outage). When that happened the
    unhandled exception bubbled out of ``asyncio.wrap_future`` and
    Starlette returned a 500 traceback — which the Traefik ingress in
    front of the pod occasionally surfaced as a 502 to the browser
    after the connection pool marked the worker unhealthy. We now
    translate *any* unhandled exception into a 200 JSON response with
    ``state="error"`` matching the runner's contract — never a 5xx,
    never a 502.

    Optional JSON body may carry ``start_date`` / ``end_date`` /
    ``interval`` (or ``time_window_start`` / ``time_window_end``) so
    Settings → Timeline can drive the export window.
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404,
            detail=f"f2dq project {name!r} not registered",
        )

    window = (body or GenerateWindowBody()).resolved()

    # Cache invalidate — best-effort, never fail the request on cache
    # outage. The runner will rebuild artefacts on disk and the
    # write-through step (after the future completes) repopulates the
    # cache.
    cache = _get_cache()
    try:
        cache.invalidate_project(name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("f2dq cache invalidate failed for %s: %s", name, exc)

    finished_at = datetime.now(timezone.utc)
    try:
        future = get_runner().regenerate(
            name,
            trigger="manual",
            start_date=window.get("start_date"),
            end_date=window.get("end_date"),
            interval=window.get("interval"),
        )
        status_obj: RunStatus = await asyncio.wrap_future(future)
    except Exception as exc:  # noqa: BLE001
        # Convert any unhandled exception to a 200 / state=error
        # response so the SPA's poll loop keeps working and the upstream
        # proxy never sees a 5xx.
        logger.exception(
            "f2dq regenerate raised an unhandled exception for %s", name,
        )
        return {
            "name": name,
            "state": "error",
            "status": "error",
            "started_at": None,
            "finished_at": finished_at.isoformat(),
            "error": "regenerate failed; see the control plane logs",
            "run_id": None,
            "engine": "fast2dev_f2dq",
            "cache_invalidated": True,
        }

    # Write-through: if the run succeeded, cache every JSON artefact.
    # Off the event loop — parsing overview + manifest is multi-MB.
    if status_obj.state in {"succeeded", "success"}:
        try:
            await asyncio.to_thread(_write_through_project, name, cache=cache)
            cache.stats.last_regen_at = (
                status_obj.finished_at.isoformat() if status_obj.finished_at else None
            )
            cache.stats.last_regen_duration_seconds = (
                status_obj.duration_seconds
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "f2dq cache write-through failed for %s: %s", name, exc,
            )

    return {
        "name": name,
        "state": status_obj.state,
        "status": status_obj.state,
        "started_at": status_obj.started_at.isoformat() if status_obj.started_at else None,
        "finished_at": status_obj.finished_at.isoformat() if status_obj.finished_at else None,
        "error": status_obj.error,
        "run_id": status_obj.run_id,
        "engine": "fast2dev_f2dq",
        "cache_invalidated": True,
    }


# ---------------------------------------------------------------------------
# IN-PROCESS GENERATE
# ---------------------------------------------------------------------------
# Direct, synchronous invocation of the new engine. Useful for
# debugging the engine from the dev workstation via curl, and as an
# alternative entry point that doesn't go through the runner's
# ThreadPoolExecutor (single-shot, blocks the request, but never holds
# the runner pool).
# ---------------------------------------------------------------------------

@router.post("/projects/{name}/generate")
async def generate_in_process(
    name: str,
    body: Optional[GenerateWindowBody] = None,
    _p: Principal = Depends(require_can_run),
) -> dict[str, Any]:
    """Run ``app.f2dq_engine.generate`` synchronously inside the request thread.

    Same shape as the CLI's stdout JSON, so an operator running
    ``python -m app.f2dq_engine generate`` locally gets the same fields
    back over HTTP. Also invalidates + writes back the cache
    (same semantics as ``/regenerate``).
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404,
            detail=f"f2dq project {name!r} not registered",
        )

    from app.f2dq_engine import generate as _f2dq_generate
    project_root = Path(summary["path"])
    if not (project_root / "dbt_project.yml").is_file():
        raise HTTPException(
            status_code=404,
            detail=f"no dbt project at {project_root} (missing dbt_project.yml)",
        )
    reports_dir_path = reports_dir(name)
    window = (body or GenerateWindowBody()).resolved()

    cache = _get_cache()
    try:
        cache.invalidate_project(name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("f2dq cache invalidate failed for %s: %s", name, exc)

    gen_kwargs: dict[str, Any] = {
        "project_dir": project_root,
        "reports_dir": reports_dir_path,
        "table_samples": await get_registry().table_samples_enabled(name),
    }
    if window.get("start_date"):
        gen_kwargs["start_date"] = window["start_date"]
    if window.get("end_date"):
        gen_kwargs["end_date"] = window["end_date"]
    if window.get("interval"):
        gen_kwargs["interval"] = window["interval"]

    try:
        result = await asyncio.to_thread(
            _f2dq_generate.generate,
            **gen_kwargs,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("f2dq engine.generate failed for %s", name)
        raise HTTPException(
            status_code=500,
            detail="f2dq generate failed; see the control plane logs",
        ) from exc

    if not result.ok:
        raise HTTPException(
            status_code=500,
            detail=result.error or "f2dq engine.generate failed",
        )

    cached_files = await asyncio.to_thread(_write_through_project, name, cache=cache)
    cache.stats.last_regen_at = result.finished_at
    cache.stats.last_regen_duration_seconds = result.duration_seconds

    return {
        "ok": result.ok,
        "project": result.project,
        "project_dir": str(result.project_dir),
        "reports_dir": str(result.reports_dir),
        "files": sorted(result.written.keys()),
        "duration_seconds": result.duration_seconds,
        "manifest_error": result.manifest_error,
        "engine": "fast2dev_f2dq",
        "cache_invalidated": True,
        "cache_written_files": sorted(cached_files),
    }


@router.get("/engine/status")
async def engine_status(
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> dict[str, Any]:
    """Lightweight engine health check + cache status.

    We don't reach out anywhere on the engine side; the cache side issues one
    bounded PING (≤ 0.5s op timeout) to keep the cache health fresh.
    """
    import sys
    try:
        from app.f2dq_engine import generate as _engine_generate
        _ = _engine_generate.generate
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=503,
            detail=f"f2dq engine not importable: {exc!r}",
        ) from exc

    cache = _get_cache()
    try:
        cache.ping()
    except Exception:  # noqa: BLE001
        pass
    return {
        "engine": "fast2dev_f2dq",
        "version": "1.0",
        "python": sys.version.split()[0],
        "no_analytics": True,
        "cache": cache.status_dict(),
    }


# ---------------------------------------------------------------------------
# Explicit cache stats / observability endpoint
# ---------------------------------------------------------------------------


@router.get("/cache/stats")
async def cache_stats(
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> dict[str, Any]:
    """Cache hit/miss/error counters + backend health for the SPA.

    The SPA already reads ``/api/f2dq/engine/status`` for a low-cardinality
    summary; this endpoint is the *debug* view — counters per artefact,
    L1 vs L2 breakdown, plus a PING to the L2 store so an operator can
    see whether the Valkey connection is live right now.

    Cheap: one bounded ``PING`` (≤ 0.5s) and a status dump. No disk I/O.
    """
    cache = _get_cache()
    try:
        cache.ping()
    except Exception:  # noqa: BLE001
        pass
    base = cache.status_dict()
    # Per-artefact hit counters (L1 + L2 combined). We expose
    # ``cache.stats`` as a flat dict the SPA can graph. Counters reset
    # only on pod restart — that's intentional, the operator compares
    # relative ratios not absolutes.
    base["hint"] = (
        "counter resets on pod restart. hit_ratio = hits / (hits + misses)."
    )
    total_hits = base.get("hits", 0)
    total_misses = base.get("misses", 0)
    total = total_hits + total_misses
    base["hit_ratio"] = (total_hits / total) if total else None
    return base


@router.post("/cache/invalidate/{name}")
async def cache_invalidate_project(
    name: str,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> dict[str, Any]:
    """Operator escape hatch: drop every cache entry for ``name``.

    Cheaper than running a full regen when the operator knows the
    on-disk JSON is good but the in-process L1 has gone stale (e.g.
    a previous run crashed mid-write and the L1 has a half-baked
    payload that didn't get invalidated). Returns the number of L2
    keys deleted.
    """
    cache = _get_cache()
    deleted = cache.invalidate_project(name)
    return {
        "project": name,
        "l2_keys_deleted": deleted,
        "ok": True,
    }


# ---------------------------------------------------------------------------
# SETTINGS + SCAN
# ---------------------------------------------------------------------------

@router.patch("/projects/{name}/settings")
async def patch_settings(
    name: str,
    payload: dict[str, Any],
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Update the per-project schedule: cron expression + enabled flag.

    Admin-only (``require_admin``) — schedule editing is an
    Administrators capability in the f2dq/f2dc role matrix.

    ``enabled`` is the SCHEDULE switch (``schedule_enabled`` column):
    ``false`` removes the APScheduler cron job so the project only ever
    regenerates via a manual trigger ("Run now"). It does NOT unenroll
    the project — enrollment stays governed by the ``DATA_QUALITY``
    flag / filesystem sync. The cron expression is validated BEFORE it
    is persisted so an invalid value can never be stored (the scheduler
    would silently skip it).
    """
    cron = payload.get("cron")
    enabled = payload.get("enabled")
    table_samples_enabled = payload.get("table_samples_enabled")
    if cron is None and enabled is None and table_samples_enabled is None:
        raise HTTPException(
            status_code=400,
            detail="body must include at least one of: cron, enabled, table_samples_enabled",
        )
    if table_samples_enabled is not None and not isinstance(table_samples_enabled, bool):
        raise HTTPException(status_code=400, detail="table_samples_enabled must be a boolean")
    if enabled is not None and not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="enabled must be a boolean")
    if cron is not None and not isinstance(cron, str):
        raise HTTPException(status_code=400, detail="cron must be a string")
    if cron is not None:
        # Validate up-front: ``update_settings`` persists first, so a bad
        # expression must never reach the DB row (the scheduler would
        # just skip it and the card would show a cron that never fires).
        try:
            _validate_cron(cron)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    row = await get_registry().update_settings(
        name, cron=cron, enabled=enabled, table_samples_enabled=table_samples_enabled
    )
    if row is None:
        raise HTTPException(status_code=404, detail=f"f2dq project {name!r} not registered")

    if table_samples_enabled is False:
        from app.f2dq_engine.generate import clear_table_samples

        await asyncio.to_thread(clear_table_samples, reports_dir(name), Path(row.path) / "target" / "f2dq")
    if table_samples_enabled is not None:
        try:
            _get_cache().invalidate_project(name)
        except Exception as exc:  # noqa: BLE001
            logger.warning("f2dq cache invalidate failed for %s: %s", name, exc)

    sched_result: dict[str, Any] = {"state": "unchanged"}
    if cron is not None or enabled is not None:
        try:
            sched_result = await reschedule_job(name, cron=cron, enabled=enabled)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "name": name,
        "cron": row.cron,
        # ``enabled`` on this endpoint always meant the schedule switch.
        "enabled": row.schedule_enabled,
        "schedule_enabled": row.schedule_enabled,
        "table_samples_enabled": row.table_samples_enabled,
        "scheduler": sched_result,
    }


@router.delete("/projects/{name}")
async def unenroll_project(
    name: str,
    purge_reports: bool = True,
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Unenroll a project from Data Quality (registry cleanup).

    Deletes the ``f2dq_projects`` row (runs cascade), the dbt project
    tree under ``/data/projects/<name>`` and, by default,
    ``/data/reports/<name>``. Removing the directory is what makes
    "Remove" stick: the boot/CI filesystem scan only re-enrolls projects
    that still exist on disk (a later CI sync re-materialises the
    project from its repository, where it stays off ``/f2dq`` unless
    ``DATA_QUALITY`` is truthy).
    """
    result = await get_registry().unenroll(name, purge_reports=purge_reports)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"f2dq project {name!r} not registered",
        )

    try:
        sched_result = await reschedule_job(name, enabled=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("f2dq unenroll: scheduler cleanup for %s failed: %s", name, exc)
        sched_result = {"state": "error", "error": str(exc)}

    try:
        cache_deleted = _get_cache().invalidate_project(name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("f2dq unenroll: cache invalidate for %s failed: %s", name, exc)
        cache_deleted = 0

    result["scheduler"] = sched_result
    result["l2_keys_deleted"] = cache_deleted
    return result


@router.post("/projects/{name}/scan")
async def rescan_project(
    name: str,
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Re-walk /data/projects for this name and reconcile the DB row."""
    diff = await get_registry().sync_with_filesystem()
    summary = await get_registry().get_project(name)
    return {"name": name, "diff": diff, "project": summary}


@router.post("/scan-all")
async def rescan_all(
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Re-walk /data/projects wholesale + re-install cron jobs."""
    diff = await get_registry().sync_with_filesystem()
    sched = await install_cron_jobs()
    return {"diff": diff, "scheduler": sched}


# ---------------------------------------------------------------------------
# LEGACY SHIMS - alerts / runs / id-based trigger
# ---------------------------------------------------------------------------

@router.get("/alerts")
async def get_alerts(
    response: Response,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> list[dict[str, Any]]:
    """Flatten every f2dq project's ``alerts.json`` into one list.

    Cache-aware. Each project's ``alerts.json`` is read
    through :func:`_cached_report_payload` (L1 + L2 hit path) so the
    SPA's poll loop doesn't hit disk on every refresh. The flatten
    step is O(n_projects × n_alerts) and runs in the request thread
    once the payloads are in memory.

    The no-cache header is set through FastAPI's injected
    ``Response`` rather than wrapping the payload in a
    ``JSONResponse`` — the route still returns a plain ``list`` so the
    declared response model and the direct-call contract (used by the
    tests) both hold.
    """
    out: list[dict[str, Any]] = []
    summaries = await get_registry().list_projects()
    cache = _get_cache()
    for summary in summaries:
        try:
            doc = _cached_report_payload(summary.name, "alerts.json", warmup=True)
        except HTTPException as exc:
            if exc.status_code == 404:
                # No alerts.json for this project — skip.
                continue
            raise
        # QA fix — live f2dq exports write alerts.json as a FLAT LIST of
        # ``{type, model, message, …}`` rows (same shape the registry's
        # ``_count_alerts`` counts). Only the legacy dict-of-lists shape
        # was handled here, so this endpoint always returned ``[]`` while
        # the project cards counted 3 alerts — the count mismatch the QA
        # pass flagged. Accept both shapes.
        if isinstance(doc, list):
            for item in doc:
                if not isinstance(item, dict):
                    continue
                payload = {"project": summary.name}
                payload.update(item)
                out.append(payload)
            continue
        if not isinstance(doc, dict):
            continue
        for alert_type, items in doc.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                payload = {"project": summary.name, "type": alert_type}
                payload.update(item)
                out.append(payload)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return out


@router.get("/projects/{name}/alerts")
async def get_project_alerts(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    """Per-project alerts.json — cache-aware.

    Mirrors ``GET /alerts`` for one project; the SPA's project-scoped
    alerts panel hits this so the global endpoint doesn't have to
    flatten every project's payload just to find the rows for one.
    """
    return await _cached_report_payload_async(
        name, "alerts.json", warmup=_optional_warmup(warmup),
    )


@router.get("/projects/{name}/schema_changes")
async def get_schema_changes(
    name: str,
    warmup: int | None = None,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> Any:
    """Per-project schema_changes.json — cache-aware."""
    return await _cached_report_payload_async(
        name, "schema_changes.json", warmup=_optional_warmup(warmup),
    )


@router.get("/runs")
async def get_runs(
    limit: int = 50,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> list[dict[str, Any]]:
    """Last ``limit`` (default 50) ``QualityRun`` rows across all f2dq projects."""
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(QualityRun).order_by(QualityRun.started_at.desc()).limit(limit)
            )
        ).scalars().all()
        out = []
        for row in rows:
            out.append({
                "id": row.id,
                "project_id": row.project_id,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                "status": row.status,
                "trigger": row.trigger,
                "error_message": row.error_message,
            })
        return out


@router.post("/projects/{project_id}/run")
async def legacy_run(
    project_id: str,
    _p: Principal = Depends(require_can_run),
) -> dict[str, Any]:
    """Legacy ``POST .../projects/{id}/run`` shim.

    The old UI used the dbt-project's primary key; the new UI uses the
    project's *name*. We accept either: an integer PK or a name string.
    """
    async with SessionLocal() as session:
        row: Optional[QualityProject] = None
        if project_id.isdigit():
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.id == int(project_id))
                )
            ).scalar_one_or_none()
        if row is None:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == project_id)
                )
            ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"f2dq project {project_id!r} not found")
    finished_at = datetime.now(timezone.utc)
    try:
        future = get_runner().regenerate(row.name, trigger="manual")
        status_obj = await asyncio.wrap_future(future)
    except Exception as exc:  # noqa: BLE001
        # Same exception-safety contract as the canonical
        # ``/regenerate`` route. Never a 5xx / 502.
        logger.exception(
            "f2dq legacy_run raised an unhandled exception for %s",
            row.name,
        )
        return {
            "status": "error",
            "project": row.name,
            "state": "error",
            "started_at": None,
            "finished_at": finished_at.isoformat(),
            "error": "run failed; see the control plane logs",
            "run_id": None,
            "engine": "fast2dev_f2dq",
            "cache_invalidated": True,
        }
    return {"status": status_obj.state, "project": row.name}


# ---------------------------------------------------------------------------
# Themed HTML view
# ---------------------------------------------------------------------------
# We render a native themed HTML page from the ``overview.json``
# + ``monitored.json`` payloads the engine produces. The SPA mounts this
# page as the iframe payload on ``/f2dq/<name>/view``.
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@router.get("/projects/{name}/view")
async def view_project(
    name: str,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> RedirectResponse:
    """F9: redirect to the React SPA at ``/f2dq/{name}/spa``.

    The native HTML view (rendered by ``app.services.shared.render``)
    is kept in the codebase for one release cycle so any deep link
    to ``/api/f2dq/projects/{name}/view`` keeps working. After that
    release the route is dropped entirely.

    Bookmarks hitting the legacy URL now bounce to the SPA tab
    ``tables`` (the operator can switch to the other tabs from
    there). The 301 status code is a hint to crawlers and CDNs
    that the canonical path is now ``/f2dq/{name}/spa``.
    """
    from fastapi.responses import RedirectResponse

    return RedirectResponse(
        url=f"/f2dq/{name}/spa/tables",
        status_code=301,
    )


# The legacy ``view_project`` body is preserved below as a private
# helper. New callers should not use it; it is kept so the cache
# invalidation path (which writes ``view_html`` artefact on the
# first SPA miss) can still be tested in isolation. External
# callers hit the 301 above.
async def _legacy_view_project(
    name: str,
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> HTMLResponse:
    """Legacy native view — superseded by ``/f2dq/{name}/spa`` (F9).

    Renders ``overview.json`` + ``monitored.json`` as a single themed
    HTML page. When the project hasn't been regenerated yet, the page
    is the "no overview yet" empty state.

    Read-through cache: the rendered HTML is cached under
    the ``view_html`` artefact key. ``POST /regenerate`` and
    ``POST /generate`` invalidate the project's key prefix, which
    includes ``view_html``, so the next read is a guaranteed MISS
    that re-renders from the (now-fresh) ``overview.json`` /
    ``monitored.json`` payloads and writes the new HTML back.
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"f2dq project {name!r} not registered")

    cache = _get_cache()
    cached = cache.get_report(name, HTML_ARTEFACT)
    if isinstance(cached, str) and cached:
        return HTMLResponse(
            content=cached,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "X-F2DQ-Project": name,
                "X-F2DQ-Source": "cache-hit",
                "X-F2DQ-Engine": "fast2dev_f2dq",
                "X-F2DQ-Cache": "HIT",
            },
        )

    summary_dict = summary.to_dict() if hasattr(summary, "to_dict") else dict(summary)
    rd = reports_dir(name)
    # Read all eight artefacts so the themed view can render
    # every panel. A missing artefact is fine; the renderer falls back to
    # an empty-state card or skips the panel entirely.
    overview = _read_json(rd / "overview.json")
    monitored = _read_json(rd / "monitored.json")
    schema_changes = _read_json(rd / "schema_changes.json")
    alerts_payload = _read_json(rd / "alerts.json")
    tests_history = _read_json(rd / "tests_history.json")
    table_samples = (
        _read_json(rd / "table_samples.json")
        if summary_dict.get("table_samples_enabled", True)
        else None
    )
    metadata = _read_json(rd / "metadata.json")
    # ``regen_url`` is exposed as a button on the empty-state card so
    # the SPA operator can populate the panel set with a single click
    # when no artefacts exist yet. The endpoint is admin-gated on the
    # server side; we just point the iframe at it.
    html = render_f2dq_page(
        project_name=summary_dict.get("name", name),
        project_path=summary_dict.get("path", ""),
        last_run_at=summary_dict.get("last_run_at"),
        last_status=summary_dict.get("last_status", "never"),
        last_error=summary_dict.get("last_error"),
        overview=overview,
        monitored=monitored,
        schema_changes=schema_changes,
        alerts=alerts_payload,
        tests_history=tests_history,
        table_samples=table_samples,
        metadata=metadata,
        regen_url=f"/api/f2dq/projects/{name}/generate",
    )
    # Best-effort write-through so the next read is a HIT. Never fail
    # the request on cache outage — the cache layer already swallowed
    # any write errors.
    cache.set_report(name, HTML_ARTEFACT, html)
    return HTMLResponse(
        content=html,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "X-F2DQ-Project": name,
            "X-F2DQ-Source": "native-fallback",
            "X-F2DQ-Engine": "fast2dev_f2dq",
            "X-F2DQ-Cache": "MISS",
        },
    )