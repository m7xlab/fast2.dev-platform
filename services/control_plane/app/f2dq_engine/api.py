"""FastAPI endpoint surface for the f2dq engine.

This module exposes ``POST /api/f2dq/projects/{name}/generate`` as an
admin-only synchronous trigger. It is mounted by ``app.routers.f2dq``
alongside the existing JSON-fetch endpoints.

The endpoint is intentionally synchronous (blocks until the run
finishes) so the SPA can render success/error immediately without a
second round-trip — same contract as the historic ``/regenerate``
endpoint. The full generation runs in-process.

Cache integration (f2dq read-through cache)
-------------------------------------------
``POST /api/f2dq/projects/{name}/generate`` invalidates the project's
cache keys BEFORE re-running the engine, then writes the fresh
artefacts back via :func:`F2dqCache.set_report` (write-through). The
status endpoint (``GET /api/f2dq/engine/status``) adds a ``cache``
section with ``ok|down`` + counters (``hits``, ``misses``,
``invalidations``, ``last_regen_at``, ``last_regen_duration_seconds``).

Telemetry off by construction — no dbt invocation, no analytics SDK.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.services.shared.paths import safe_join, safe_name
from app.config import settings
from app.deps import Principal, require_admin, require_group
from app.security.rbac_map import DATA_QUALITY_GROUP
from app.services.quality.registry import (
    PROJECTS_ROOT,
    REPORTS_ROOT,
    ProjectRegistry,
    reports_dir as _reports_dir,
)

from . import generate as generate_mod
from .cache import (
    CacheStats,
    F2dqCache,
    REPORT_ARTEFACTS,
    get_cache as _get_cache,
)

_log = logging.getLogger("control_plane.f2dq_engine.api")

router = APIRouter(prefix="/api/f2dq", tags=["f2dq-engine"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Files written by ``generate.generate()`` whose contents we cache as
# the corresponding JSON artefact. The mapping is filename -> artefact
# key (see ``cache.REPORT_ARTEFACTS``).
_GENERATED_TO_ARTEFACT: dict[str, str] = {
    "overview.json": "overview",
    "monitored.json": "monitored",
    "alerts.json": "alerts",
    "schema_changes.json": "schema_changes",
    "tests_history.json": "tests_history",
    "dbt_manifest.json": "dbt_manifest",
}


def _cache_generated_payloads(
    *, project: str, reports_dir_path: Path, cache: F2dqCache
) -> dict[str, int]:
    """Read the freshly-written JSON files and write them into the cache.

    Called by ``POST /generate`` after a successful ``generate()`` run.
    Reads the files from disk (not the in-memory ``GenerateResult``)
    so the cache content is byte-identical to what subsequent reads
    would serve from disk. Returns ``{filename: bytes_cached}`` for
    the response payload — useful for ``/engine/status`` debugging.

    Failures here MUST NOT bubble up: cache is best-effort. We log
    the miss and return an empty dict.
    """
    out: dict[str, int] = {}
    for filename, artefact in _GENERATED_TO_ARTEFACT.items():
        path = reports_dir_path / filename
        if not path.exists():
            continue
        try:
            import json as _json
            payload = _json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:  # noqa: BLE001
            _log.warning(
                "f2dq.cache.write_skip project=%s artefact=%s err=%s",
                project, artefact, exc,
            )
            continue
        try:
            cache.set_report(project, artefact, payload)
            out[filename] = len(path.read_bytes())
        except Exception as exc:  # noqa: BLE001
            # set_report never raises, but guard anyway.
            _log.warning(
                "f2dq.cache.write_fail project=%s artefact=%s err=%s",
                project, artefact, exc,
            )
    return out


@router.post("/projects/{name}/generate")
async def generate_endpoint(
    name: str,
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Trigger an f2dq generate run for the named project.

    Blocks until the run finishes. Returns the same dict shape the CLI
    emits (``{ok, project, files, ...}``). The caller can hand the dict
    straight to the SPA as the response body.

    Invalidates the project's cache keys BEFORE re-running
    the engine, then writes the fresh artefacts back via write-through.
    Reads (``GET /projects/{name}/view`` and the artefact readers) never
    trigger generation; they only fill the cache when a manual regen
    produced it (or via the optional ``warmup=1`` flag).
    """
    try:
        project_root = safe_join(PROJECTS_ROOT, safe_name(name))
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid project name")
    if not (project_root / "dbt_project.yml").is_file():
        raise HTTPException(
            status_code=404,
            detail=f"no dbt project at {project_root} (missing dbt_project.yml)",
        )
    reports_dir = _reports_dir(name)

    # 1) Invalidate the project's cache. Best-effort — never
    #    fail the request on cache outage.
    cache = _get_cache()
    try:
        cache.invalidate_project(name)
    except Exception as exc:  # noqa: BLE001
        _log.warning("f2dq cache invalidate failed for %s: %s", name, exc)

    # 2) Run the engine in a worker thread.
    try:
        result = await asyncio.to_thread(
            generate_mod.generate,
            project_dir=project_root,
            reports_dir=reports_dir,
        )
    except Exception as exc:  # noqa: BLE001
        _log.exception("f2dq generate failed for %s", name)
        raise HTTPException(
            status_code=500,
            detail=f"f2dq generate crashed: {exc!r}",
        ) from exc

    if not result.ok:
        raise HTTPException(
            status_code=500,
            detail=result.error or "f2dq generate failed",
        )

    # 3) Write-through: cache the freshly-written JSON artefacts so the
    #    next read is a HIT. Skip on cache outage (the cache layer
    #    already swallowed the failure).
    cached_bytes = _cache_generated_payloads(
        project=name, reports_dir_path=reports_dir, cache=cache,
    )

    # 4) Update status counters. ``last_regen_at`` is ISO 8601 UTC.
    cache.stats.last_regen_at = datetime.now(tz=timezone.utc).isoformat()
    cache.stats.last_regen_duration_seconds = result.duration_seconds

    # 5) Best-effort registry refresh so the SPA's project grid reflects
    #    the new artefact set immediately. We import lazily to avoid a
    #    circular import at module load time.
    try:
        from app.db import SessionLocal
        from app.models.quality import QualityProject
        from sqlalchemy import select, update
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
            if row is not None:
                row.last_status = "success"
                row.last_error = None
                row.last_run_at = datetime.now(tz=timezone.utc)
                await session.commit()
    except Exception:  # noqa: BLE001
        _log.warning("could not mark QualityProject success for %s", name)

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
        "cache_written_files": sorted(cached_bytes),
    }


@router.get("/engine/status")
async def engine_status(
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
) -> dict[str, Any]:
    """Lightweight health check — confirms the engine module is importable.

    We don't reach out anywhere; the only thing we check is that the engine imports
    cleanly and reports its version. Includes a ``cache``
    section with health + counters.
    """
    import sys
    import importlib
    try:
        mod = importlib.import_module("app.f2dq_engine")
        # Force an attribute resolution to catch ImportError on first use
        _ = mod.generate
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=503,
            detail=f"f2dq engine not importable: {exc!r}",
        ) from exc

    cache = _get_cache()
    # Eager health probe: a single PING keeps the cache state fresh
    # but is bounded by the 0.5s op timeout — never stalls the SPA.
    try:
        cache.ping()
    except Exception:  # noqa: BLE001
        pass
    return {
        "engine": "fast2dev_f2dq",
        "version": "1.0",
        "python": sys.version.split()[0],
        "projects_root": str(PROJECTS_ROOT),
        "reports_root": str(REPORTS_ROOT),
        "cache": cache.status_dict(),
    }