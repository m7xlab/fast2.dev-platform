"""dbt-engine router: single compile action + cache fan-out.

Mounted at ``/api/dbt`` so the ``dbt-projects`` console can
deep-link the compile button there. Mirrors the existing
``f2dq_engine.api`` shape (``POST /projects/{name}/generate``) so the
SPA can keep one mental model: "every project has a /generate style
endpoint that produces the artefacts the layers consume".

Endpoints
---------
  POST   /api/dbt/projects/{name}/compile      trigger compile, invalidate all 3 cache layers
  GET    /api/dbt/projects/{name}/compile-status  last compile result + cache counters
  GET    /api/dbt/engine/status               engine health + per-project counters
  POST   /api/dbt/projects/{name}/cache/invalidate  drop all cache keys for the project

Cache fan-out (the central point)
---------------------------------
A single ``compile_project`` action invalidates three cache prefixes
on success so the next read populates them from disk:

  * ``dbt:v1:<project>:*``    (this module — target/ artefacts)
  * ``f2dq:v1:<project>:*``   (engine module)
  * ``f2dc:v1:<project>:*``   (catalog module)

Telemetry off by construction — no dbt invocation from the *read*
paths, no analytics SDK, no outbound HTTP.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException

from app.services.shared.paths import safe_join, safe_name
from app.deps import Principal, require_admin, require_group
from app.security.rbac_map import DATA_PROJECT_MGMT_GROUP
from app.services.catalog.registry import (
    PROJECTS_ROOT as F2DC_PROJECTS_ROOT,
    get_registry as get_catalog_registry,
    manifest_path as f2dc_manifest_path,
    site_dir as f2dc_site_dir,
)
from app.services.quality.registry import (
    PROJECTS_ROOT as F2DQ_PROJECTS_ROOT,
    get_registry as get_quality_registry,
    reports_dir as f2dq_reports_dir,
)

# NOTE: import the *submodule* (not the re-exported ``compile`` function)
# so ``compile_mod.compile`` resolves to the canonical entry point and
# ``compile_mod._stamp_artefacts`` is reachable. ``app/dbt_engine/__init__.py``
# does ``from .compile import compile``, which rebinds
# ``app.dbt_engine.compile`` to the function and shadows the submodule
# attribute. We use ``importlib.import_module`` so we always get the
# real module object regardless of any later rebinding.
import importlib as _il
from ..dbt_engine.compile import (
    compile as compile_fn,
    ARTEFACT_FILES,
    CompileResult,
    artefact_file,
)

compile_mod = _il.import_module("app.dbt_engine.compile")
from ..f2dq_engine.cache import (
    HTML_ARTEFACT,
    REPORT_ARTEFACTS,
    get_cache as _get_f2dq_cache,
)

logger = logging.getLogger("control_plane.dbt_engine.router")
router = APIRouter(prefix="/api/dbt", tags=["dbt-engine"])


# ---------------------------------------------------------------------------
# Cache fan-out
# ---------------------------------------------------------------------------

def _all_project_prefixes(project: str) -> list[str]:
    """Every cache-key prefix the compile must invalidate on success.

    Three logical layers share the same per-project compile result:

    * ``dbt:v1:<project>:*``   (target/manifest, target/catalog, run_results)
    * ``f2dq:v1:<project>:*``  (engine artefacts + view_html)
    * ``f2dc:v1:<project>:*``  (per-file + page cache — populated by the
                                catalog routers reading from disk after
                                a compile)

    The catalog module doesn't have a versioned cache yet, but the
    prefix is reserved so a future fan-out helper can land
    without bumping ``KEY_VERSION``.
    """
    return [
        f"dbt:v1:{project}:",
        f"f2dq:v1:{project}:",
        f"f2dc:v1:{project}:",
    ]


def invalidate_project_caches(project: str) -> dict[str, int]:
    """Drop every cache key in every layer's namespace for ``project``.

    Three logical layers share the same per-project compile result;
    one ``compile`` action invalidates all three so the next read
    populates them from disk. The function returns a per-layer count
    so the response body can prove the fan-out happened.

    Best-effort: never raises (matches the ``cache.invalidate_project``
    contract). A dead Valkey degrades to ``0`` for the L2 layer —
    the CP still serves the request.
    """
    out: dict[str, int] = {"dbt": 0, "f2dq": 0, "f2dc": 0}

    # 1. f2dq — the L1+L2 cache. Same singleton as the API.
    try:
        cache = _get_f2dq_cache()
        out["f2dq"] = int(cache.invalidate_project(project) or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("f2dq cache invalidate failed for %s: %s", project, exc)

    # 2. dbt + f2dc — share the same Valkey instance as f2dq (single
    #    connection pool); we SCAN+DEL the two reserved prefixes so a
    #    future LAP-28b cache module that lands in either namespace
    #    inherits the invalidation for free. This is the centralised
    #    "single compile refreshes everything" guarantee from the brief.
    try:
        cache = _get_f2dq_cache()
        client = getattr(cache, "_client", None)
        if client is None:
            # Valkey unreachable — both layers report 0.
            return out
        for layer_prefix in (f"dbt:v1:{project}:", f"f2dc:v1:{project}:"):
            deleted = 0
            scan_count = 200
            try:
                cursor = 0
                while True:
                    cursor, keys = client.scan(
                        cursor=cursor,
                        match=layer_prefix + "*",
                        count=scan_count,
                    )
                    if keys:
                        deleted += int(client.delete(*keys))
                    if cursor == 0:
                        break
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "scan/delete failed for prefix %s: %s", layer_prefix, exc
                )
            if layer_prefix.startswith("dbt:"):
                out["dbt"] = deleted
            else:
                out["f2dc"] = deleted
    except Exception as exc:  # noqa: BLE001
        logger.warning("dbt/f2dc cache invalidate failed for %s: %s", project, exc)
    return out


# ---------------------------------------------------------------------------
# Engine status
# ---------------------------------------------------------------------------

@router.get("/engine/status")
async def engine_status(
    _p: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
) -> dict[str, Any]:
    """Engine health probe + per-project compile counters.

    Surfaces:

    * ``compile_count`` / ``compile_duration_ms`` / ``last_compile_at``
      per project (in-process dict, populated by ``POST /compile``).
    * L2 cache status (``f2dq`` cache + the Valkey URL it points at).
    * dbt version string (best-effort ``dbt --version``).
    """
    # Per-project counters
    counters = _counters_snapshot()
    cache = _get_f2dq_cache()
    cache_status = cache.status_dict()
    return {
        "engine": "fast2dev_dbt_engine",
        "version": "1.0",
        "projects_root": str(_projects_root()),
        "counters": counters,
        "cache": cache_status,
        "key_prefixes": _all_project_prefixes(""),  # sample shape, no project
    }


@router.get("/projects/{name}/compile-status")
async def compile_status(
    name: str,
    _p: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
) -> dict[str, Any]:
    """Last compile result + cache counters for ``name``."""
    counters = _counters_snapshot()
    counter = counters.get(name, _empty_counter_dict())
    project_root = _project_root(name)
    artefacts = compile_mod._stamp_artefacts(project_root / "target")
    return {
        "project": name,
        "project_dir": str(project_root),
        "target_dir": str(project_root / "target"),
        "compile": counter,
        "artefacts_on_disk": artefacts.to_dict(),
        "cache_invalidations": _last_invalidation(name),
    }


@router.post("/projects/{name}/cache/invalidate")
async def invalidate_cache(
    name: str,
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Force-drop every cache key for ``name`` without re-compiling.

    Useful when an operator wants to re-read from disk immediately
    after editing a JSON artefact by hand.
    """
    dropped = invalidate_project_caches(name)
    return {"project": name, "dropped": dropped}


# ---------------------------------------------------------------------------
# THE compile endpoint
# ---------------------------------------------------------------------------

@router.post("/projects/{name}/compile")
async def compile_project(
    name: str,
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Run the single-compile action for one project.

    Blocks until the run finishes. On success:

    1. ``dbt deps`` + ``dbt parse`` ran ONCE in this pod.
    2. ``target/manifest.json``, ``target/run_results.json``,
       ``target/sources.json`` are written under
       ``<projects_root>/<name>/target/``.
    3. Every cache layer (``dbt``, ``f2dq``, ``f2dc``) drops every key
       under its per-project prefix so the next read is a guaranteed
       MISS that re-reads from disk.

    The endpoint never shells out to ``dbdocs generate`` — that path
    needs a GCS SA we don't have in the CP pod (google-cloud-storage
    3.0 imports ``google.cloud.aiplatform.models`` which raises
    ``FutureWarning`` at import time). The baked site fallback in
    :mod:`app.routers.sites_built` covers the iframe until a sibling
    Job pod with the SA is available.
    """
    project_root = _project_root(name)
    if not (project_root / "dbt_project.yml").is_file():
        raise HTTPException(
            status_code=404,
            detail=f"no dbt project at {project_root} (missing dbt_project.yml)",
        )

    # 1) Run compile in a worker thread so the request doesn't block the
    #    event loop (dbt can take minutes).
    result: CompileResult = await asyncio.to_thread(
        compile_mod.compile,
        name,
        project_root=project_root,
    )

    # 2) Record per-project counters (in-process dict — surfaced via
    #    ``/api/dbt/engine/status``).
    _record_compile(name, result)

    if not result.ok:
        raise HTTPException(
            status_code=500,
            detail=result.error or "dbt compile failed",
        )

    # 3) Cache fan-out — the central contract. Every layer that
    #    consumes this project's artefacts has its prefix invalidated
    #    here so the next read is a guaranteed MISS that re-populates
    #    from the freshly-written target/ files.
    dropped = invalidate_project_caches(name)
    _record_invalidation(name, dropped)

    # 4) Best-effort registry refresh so the SPA's project grid reflects
    #    the new artefact set immediately (model_count + column_count
    #    change with the manifest).
    try:
        await get_catalog_registry().sync_with_filesystem()
    except Exception:  # noqa: BLE001
        logger.warning("catalog registry sync failed after compile of %s", name)

    return {
        "ok": result.ok,
        "project": result.project,
        "project_dir": str(result.project_dir),
        "target_dir": str(result.target_dir),
        "duration_seconds": result.duration_seconds,
        "deps_seconds": result.deps_seconds,
        "parse_seconds": result.parse_seconds,
        "artefacts": result.artefacts.to_dict(),
        "cache_invalidated": dropped,
        "engine": "fast2dev_dbt_engine",
        # Cache-key prefixes the compile bumped — surfaced in the
        # response so the SPA / operator can assert the fan-out.
        "cache_prefixes_bumped": _all_project_prefixes(name),
    }


# ---------------------------------------------------------------------------
# Internal helpers — counters + path resolution
# ---------------------------------------------------------------------------

# In-process per-project counters. The f2dq cache layer already keeps
# ``hits`` / ``misses`` / ``errors``; the dbt-engine layer keeps the
# compile-specific counters (``compile_count``,
# ``compile_duration_ms``, ``last_compile_at``) so an operator can
# tell which projects get compiled often vs which have been stale for
# weeks.
_compile_counters: dict[str, dict[str, Any]] = {}
_invalidations_last: dict[str, dict[str, Any]] = {}
_counters_lock = __import__("threading").Lock()


def _empty_counter_dict() -> dict[str, Any]:
    return {
        "compile_count": 0,
        "compile_duration_ms": 0,
        "last_compile_at": None,
        "last_ok": None,
        "last_error": None,
    }


def _counters_snapshot() -> dict[str, dict[str, Any]]:
    with _counters_lock:
        return {
            name: dict(_compile_counters.get(name, _empty_counter_dict()))
            for name in sorted(_compile_counters.keys())
        }


def _record_compile(name: str, result: CompileResult) -> None:
    with _counters_lock:
        counter = _compile_counters.setdefault(name, _empty_counter_dict())
        counter["compile_count"] = int(counter["compile_count"]) + 1
        if result.duration_seconds is not None:
            counter["compile_duration_ms"] = int(result.duration_seconds * 1000)
        counter["last_compile_at"] = result.finished_at
        counter["last_ok"] = result.ok
        counter["last_error"] = result.error


def _record_invalidation(name: str, dropped: dict[str, int]) -> None:
    with _counters_lock:
        _invalidations_last[name] = {
            "at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
            "dropped": dict(dropped),
        }


def _last_invalidation(name: str) -> dict[str, Any]:
    with _counters_lock:
        return dict(_invalidations_last.get(name, {}))


def _projects_root() -> Path:
    """Read the projects root with the same precedence the registries use."""
    import os

    p = (
        os.getenv("F2DC_PROJECTS_ROOT")
        or os.getenv("F2DQ_PROJECTS_ROOT")
        or os.getenv("F2QA_PROJECTS_ROOT")
        or "/data/projects"
    )
    return Path(p)


def _project_root(name: str) -> Path:
    return safe_join(_projects_root(), safe_name(name))