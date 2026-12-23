"""JSON aggregate endpoint ``GET /api/dbt/projects/{name}``.

The HTML umbrella console lives at ``/dbt/projects/<name>`` (see
``app.routers.dbt_projects``). This router adds the JSON twin at
``/api/dbt/projects/<name>`` so an SPA / API consumer can deep-link one
endpoint and get the same three-layer health view as a JSON document.

What it returns
---------------

* ``name`` / ``path``                       — dbt project identity
* ``catalog``                              — f2dc summary (status, model/column counts, has_erd, …)
* ``quality``                              — f2dq summary (status, last run, alerts, drifts)
* ``compile``                              — dbt-engine counters (last compile + cache invalidation)
* ``engines``                              — engine version + projects root + cache status

RBAC
----
Same as the HTML console: ``DATA_PROJECT_MGMT_GROUP`` membership. The
endpoint never shells out to ``dbt`` / ``dbdocs`` — all data comes
from in-process registries + the manifest on disk. No invocation of
the upstream dbt project is necessary.

Why a separate router
---------------------
``app.routers.dbt_engine`` is mounted at ``/api/dbt`` and would shadow
``/projects/{name}`` if we added a bare ``@router.get("/projects/{name}")``
inside it (the existing engine routes are at
``/projects/{name}/compile`` / ``/compile-status`` / ``/cache/invalidate``
— they coexist with this GET on the same prefix). We deliberately
mount this router BEFORE the engine router in ``app/main.py`` so the
GET wins on the exact ``/projects/{name}`` path.

Authentication
--------------
``require_group(DATA_PROJECT_MGMT_GROUP)`` — same as the HTML page. A
user who can see one can see the other. The endpoint returns 401
(``{"detail":"Not authenticated"}``) when unauth'd and 404 when the
project is unknown to BOTH registries (f2dc + f2dq).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException

from app.deps import Principal, require_group
from app.security.rbac_map import DATA_PROJECT_MGMT_GROUP
from app.services.catalog.registry import (
    get_registry as get_catalog_registry,
    manifest_path,
    request_manifest_path,
)
from app.services.quality.registry import (
    get_registry as get_quality_registry,
)

logger = logging.getLogger("control_plane.dbt_project_summary")
router = APIRouter(prefix="/api/dbt", tags=["dbt-project-summary"])


def _safe_read_json(path: Path) -> Optional[dict[str, Any]]:
    """Best-effort manifest read; missing or unreadable → None."""
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _compile_summary(name: str) -> dict[str, Any]:
    """Best-effort read of the dbt-engine per-project counters.

    The counters live in ``app.routers.dbt_engine`` (a separate module
    so a worker that hasn't started the dbt-engine module yet still
    renders the page). Importing lazily keeps the failure mode bounded:
    a missing module returns an empty summary instead of a 500.
    """
    try:
        from app.routers.dbt_engine import _counters_snapshot, _last_invalidation

        counters = _counters_snapshot()
        compile_counter = counters.get(name, {}) or {}
        return {
            "compile_count": int(compile_counter.get("compile_count", 0)),
            "compile_duration_ms": int(compile_counter.get("compile_duration_ms", 0)),
            "last_compile_at": compile_counter.get("last_compile_at"),
            "last_ok": compile_counter.get("last_ok"),
            "last_error": compile_counter.get("last_error"),
            "last_invalidation": _last_invalidation(name),
        }
    except Exception:  # noqa: BLE001
        return {
            "compile_count": 0,
            "compile_duration_ms": 0,
            "last_compile_at": None,
            "last_ok": None,
            "last_error": None,
            "last_invalidation": {},
        }


def _engines_summary() -> dict[str, Any]:
    """Engine identity + cache status. Best-effort; never raises."""
    out: dict[str, Any] = {
        "engine": "fast2dev_dbt_engine",
        "version": "1.0",
        "projects_root": None,
        "cache": {},
    }
    try:
        import os

        out["projects_root"] = (
            os.getenv("F2DC_PROJECTS_ROOT")
            or os.getenv("F2DQ_PROJECTS_ROOT")
            or os.getenv("F2QA_PROJECTS_ROOT")
            or "/data/projects"
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        from app.f2dq_engine.cache import get_cache as _get_f2dq_cache

        out["cache"] = _get_f2dq_cache().status_dict()
    except Exception:  # noqa: BLE001
        pass
    return out


@router.get("/projects/{name}", summary="JSON aggregate of f2dc + f2dq + dbt-engine for one project")
async def project_summary(
    name: str,
    _p: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
) -> dict[str, Any]:
    """Return the three-layer health snapshot for ``name``.

    Status codes
    -----------

    * ``200`` — project is registered in ``f2dc`` OR ``f2dq``.
    * ``401`` — caller is not authenticated (raised by ``require_group``).
    * ``404`` — project is unknown to BOTH registries.

    The endpoint never invokes dbt / dbdocs — all data comes from the
    in-process registries + the per-project ``target/manifest.json``.
    """
    catalog = await get_catalog_registry().get_project(name)
    quality = await get_quality_registry().get_project(name)

    if catalog is None and quality is None:
        raise HTTPException(
            status_code=404,
            detail=f"dbt project {name!r} not registered in f2dc or f2dq",
        )

    # Normalise to dict so the JSON response carries the .to_dict()
    # shape regardless of which registry backend the live pod is
    # running (production returns dataclass instances; legacy
    # code-paths may return plain dicts).
    catalog_dict: Optional[dict[str, Any]] = None
    if catalog is not None:
        if isinstance(catalog, dict):
            catalog_dict = catalog
        elif hasattr(catalog, "to_dict"):
            catalog_dict = catalog.to_dict()
        else:
            catalog_dict = None  # unknown; don't 500

    quality_dict: Optional[dict[str, Any]] = None
    if quality is not None:
        if isinstance(quality, dict):
            quality_dict = quality
        elif hasattr(quality, "to_dict"):
            quality_dict = quality.to_dict()

    # Resolve project path + manifest best-effort. The catalog
    # registry always carries the canonical path; the quality one is
    # only used as a fallback.
    if catalog_dict is not None:
        project_path = catalog_dict.get("path", "")
    elif quality_dict is not None:
        project_path = quality_dict.get("path", "")
    else:
        project_path = ""

    return {
        "name": name,
        "path": project_path,
        "catalog": catalog_dict,
        "quality": quality_dict,
        "compile": _compile_summary(name),
        "engines": _engines_summary(),
        # Helpful link from JSON consumers → the umbrella HTML page.
        "links": {
            "html_console": f"/dbt/projects/{name}",
            "compile": f"/api/dbt/projects/{name}/compile",
            "compile_status": f"/api/dbt/projects/{name}/compile-status",
            "f2dc_files": f"/api/f2dc/projects/{name}/files/index.html",
            "f2dq_view": f"/api/f2dq/projects/{name}/view",
        },
        "manifest_loaded": _safe_read_json(request_manifest_path(name)) is not None,
    }