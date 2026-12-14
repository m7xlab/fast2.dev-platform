"""F2DC (Fast2Dev Data Catalog) router.

This is the new canonical router mounted under ``/api/f2dc/*``. We fork
the upstream ``dbdocs`` Python CLI (MIT-licensed, repo at
``services/governance/dbt-docs``) and re-name the fork ``f2dc`` (fast2.dev
Catalog). The dbt-docs repo itself is NOT modified — we ``pip install``
the published ``dbdocs`` package, run ``dbdocs generate`` against each
project, and serve the resulting ``target/site/`` artefacts through this
router.

This router is backend-only: the runner produces ``target/site/`` and
we serve it verbatim. The upstream React Flow SPA is mounted as an iframe
on the SPA route ``/f2dc/<name>/view``; porting it into our SPA is later
work. This router's ``/projects/<name>/files/<filename>`` endpoint is what
makes the iframe work — the iframe's ``src`` is
``/api/f2dc/projects/<name>/files/index.html``.

RBAC: ``DATA_CATALOG`` group for reads (all three app roles —
Administrators / Users / Viewers); the run trigger (``POST
/regenerate``) requires the Administrators or Users role
(``require_can_run``); destructive endpoints (``PATCH /settings``,
``DELETE /projects/{name}``, ``POST /scan``, ``POST /scan-all``)
additionally require the ``admin`` realm role.

End-points (all under ``/api/f2dc``):

  GET    /projects                                          list w/ summary
  GET    /projects/{name}                                   meta + summary
  GET    /projects/{name}/files/{filename:path}             serve site static files
  GET    /projects/{name}/regen-status                      in-memory status
  POST   /projects/{name}/regenerate                        trigger build
  PATCH  /projects/{name}/settings                          retired (410 — no f2dc schedule)
  DELETE /projects/{name}                                  unenroll (registry cleanup)
  POST   /projects/{name}/scan                              force rescan
  POST   /scan-all                                          wholesale rescan
  GET    /builds                                            recent f2dc builds
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import select

from app.db import SessionLocal
from app.deps import Principal, require_admin, require_can_run, require_group
from app.models.catalog import CatalogBuild, CatalogProject
from app.security.rbac_map import DATA_CATALOG_GROUP
from app.services.catalog.registry import (
    get_registry,
    manifest_path,
    report_site_dir,
    site_dir,
)
from app.services.catalog.runner import BuildStatus, get_runner
from app.services.shared.render import render_f2dc_empty, render_f2dc_page
# Pre-built static sites baked at image build time. The
# runtime path NEVER shells out to ``dbt docs generate`` / ``dbdocs
# generate``; the iframe on the SPA's /f2dc/<name>/view route instead
# serves from the per-project baked site under
# ``/app/static/sites_built/f2dc_<name>/`` (or falls back to a themed
# empty state if no baked site is present). The baked-site directory
# import is lazy so unit tests can monkeypatch ``BUILT_SITES_ROOT``
# without paying for the static-file-import cost at module-load time.
from app.routers.sites_built import BUILT_SITES_ROOT as _BUILT_SITES_ROOT

logger = logging.getLogger("control_plane.f2dc.router")
router = APIRouter(prefix="/api/f2dc", tags=["f2dc"])


# ---------------------------------------------------------------------------
# Static file serving (the iframe-loadable site payload)
# ---------------------------------------------------------------------------

# Files we always serve verbatim without ``Cache-Control: no-cache`` are
# versioned assets (have a hash in the filename). The dbdocs SPA bundle
# uses Vite-style ``assets/<name>-<H8>.js`` so we can be permissive on
# those; everything else (index.html, dbdocs-data.json.gz) is revalidated
# per request so a freshly-built site is immediately visible to the iframe.
_STATIC_VERSIONED_PREFIX = "assets/"


def _content_type_for(filename: str) -> str:
    """Best-effort content-type from filename extension.

    Falls back to ``application/octet-stream`` for unknown extensions so we
    never accidentally claim a fake type.
    """
    ctype, _ = mimetypes.guess_type(filename)
    return ctype or "application/octet-stream"


def _safe_join(root: Path, *parts: str) -> Path | None:
    """Join ``root`` with ``parts`` and reject path-traversal escapes.

    Returns ``None`` if the resolved path escapes ``root`` — callers
    translate that to a 404 (never a 403; we don't reveal existence).
    """
    try:
        candidate = (root.joinpath(*parts)).resolve()
        candidate.relative_to(root.resolve())  # raises ValueError if outside
        return candidate
    except (ValueError, OSError):
        return None


# ---------------------------------------------------------------------------
# LIST + META
# ---------------------------------------------------------------------------

@router.get("/projects")
async def list_projects(
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> list[dict[str, Any]]:
    """List every registered f2dc project with last-build summary."""
    summaries = await get_registry().list_projects()
    return [s.to_dict() for s in summaries]


@router.get("/projects/{name}")
async def get_project(
    name: str,
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> dict[str, Any]:
    """Return the meta + summary for one project, 404 if missing."""
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404, detail=f"f2dc project {name!r} not registered"
        )
    return summary


# ---------------------------------------------------------------------------
# Static file serving (the iframe payload)
# ---------------------------------------------------------------------------

@router.get("/projects/{name}/files/{filename:path}")
async def serve_site_file(
    name: str,
    filename: str,
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> Any:
    """Serve a single file from the baked / pre-built f2dc site.

    This is the endpoint the SPA's iframe calls when it loads
    ``index.html``, the SPA's ``assets/*``, etc.

    Runtime path NEVER invokes dbt / dbdocs. The fallback
    order is:

    1. **Per-project baked site** at
       ``<BUILT_SITES_ROOT>/f2dc_<name>/`` — the directory the
       ``build_local_demo_sites.sh`` script wrote at image-build time.
       These are pre-rendered themed HTML pages with the project's
       models baked in; the iframe loads them verbatim. Future
       per-project pre-bakes (e.g. via a ``build-sites.sh`` hook that
       generates one directory per registered project) drop into the
       same path with no router change.
    2. **Legacy ``target/site/``** at
       ``<projects_root>/<name>/target/site/`` — preserved for
       operators with an old build that ran ``dbt docs generate`` +
       ``dbdocs generate`` before the GCS 3.0 import error broke the
       subprocess. If that ever resurrects, the iframe keeps working.
       Nothing in this endpoint *invokes* dbt / dbdocs; we only read
       whatever happens to be on disk.
    3. **Themed native shell** — when the iframe asks for ``index.html``
       (or ``__native__`` or empty) and neither directory has the
       requested file, we render the themed ``render_f2dc_page`` /
       ``render_f2dc_empty`` shell so the SPA never sees a traceback
       or a 30-line error payload. The error reason (missing baked
       site, no manifest yet, …) is logged at WARNING level so an
       operator can grep for it.

    The ``__native__`` magic filename is still honoured: requesting
    ``/files/__native__`` always returns the themed shell (used by the
    SPA to force the native page while a build is in flight).

    ``Cache-Control: no-cache`` is set on HTML + data so a freshly-built
    site is visible without a hard reload; bundled assets (under
    ``assets/``) are versioned by Vite so they get the default browser
    cache.

    For ``.gz`` files we set ``Content-Encoding: gzip`` (and strip the
    ``.gz`` suffix from ``Content-Type``) so browsers decompress them
    transparently.
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404, detail=f"f2dc project {name!r} not registered"
        )

    site = site_dir(name)
    reports_site = report_site_dir(name)
    baked_dir = _BUILT_SITES_ROOT / f"f2dc_{name}"

    # --- Baked site first -------------------------------------
    # The runtime path NEVER shells out to ``dbt docs generate``. We
    # serve whatever is already on disk in this priority order:
    #   1. per-project baked site (preferred)
    #   2. reports site (``/data/reports/<name>/f2dc/`` — the runner's
    #      regeneration output; shared PVC with f2dq)
    #   3. legacy ``target/site/`` (operator's local build)
    #   4. themed empty-state shell for ``index.html`` /
    #      ``__native__`` requests
    target: Path | None = None
    served_from: str | None = None
    for candidate_dir, source_label in (
        (baked_dir, "baked-site"),
        (reports_site, "reports-site"),
        (site, "target-site"),
    ):
        if not candidate_dir.is_dir():
            continue
        candidate = _safe_join(candidate_dir, filename)
        if candidate is not None and candidate.is_file():
            target = candidate
            served_from = source_label
            break

    wants_native = filename == "__native__" or filename in ("", "index.html")
    if (target is None or not target.is_file()) and wants_native:
        # Render the themed shell. Never expose a traceback or 502 to
        # the SPA — even when both baked and target sites are absent,
        # the operator gets a friendly page + a log line.
        theme = "light"
        manifest = None
        m_path = manifest_path(name)
        if m_path.is_file():
            try:
                manifest = json.loads(m_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = None
        summary_dict = summary if isinstance(summary, dict) else {}
        project_path = summary_dict.get("path") or (
            str(site.parent.parent) if site else ""
        )
        last_build_at = summary_dict.get("last_build_at")
        last_status = summary_dict.get("last_status") or "never"
        last_error = summary_dict.get("last_error")
        # Prefer the baked site when present so the model list / column
        # stats reflect the pre-baked artefact instead of an empty
        # ``target/site/``. Falls back to ``render_f2dc_empty`` when
        # there is no baked site AND no ``target/site/`` for the
        # renderer to advertise.
        if baked_dir.is_dir():
            html = render_f2dc_page(
                project_name=summary_dict.get("name", name),
                project_path=project_path,
                manifest=manifest,
                site_dir=baked_dir,
                last_build_at=last_build_at,
                last_status=last_status,
                last_error=last_error,
                theme=theme,
            )
        elif reports_site.exists():
            html = render_f2dc_page(
                project_name=summary_dict.get("name", name),
                project_path=project_path,
                manifest=manifest,
                site_dir=reports_site,
                last_build_at=last_build_at,
                last_status=last_status,
                last_error=last_error,
                theme=theme,
            )
        elif site.exists():
            html = render_f2dc_page(
                project_name=summary_dict.get("name", name),
                project_path=project_path,
                manifest=manifest,
                site_dir=site,
                last_build_at=last_build_at,
                last_status=last_status,
                last_error=last_error,
                theme=theme,
            )
        else:
            html = render_f2dc_empty(
                project_name=summary_dict.get("name", name),
                project_path=project_path,
                theme=theme,
            )
        logger.warning(
            "f2dc iframe empty-state project=%s requested=%r baked=%s reports=%s target_site=%s",
            name,
            filename,
            baked_dir.exists(),
            reports_site.exists(),
            site.exists(),
        )
        return HTMLResponse(
            content=html,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "X-F2DC-Project": name,
                "X-F2DC-Source": "native-fallback",
            },
        )

    if target is None or not target.is_file():
        logger.warning(
            "f2dc iframe file not found project=%s requested=%r",
            name, filename,
        )
        raise HTTPException(
            status_code=404, detail=f"file {filename!r} not found in site"
        )

    is_gz = filename.endswith(".gz")
    raw_name = filename[:-3] if is_gz else filename
    content_type = _content_type_for(raw_name)
    # Browsers default JSON fetching to ``application/octet-stream`` without
    # this; dbdocs-data is JSON even though it's served gzipped.
    if raw_name.endswith(".json") and content_type == "application/octet-stream":
        content_type = "application/json"

    cache_control = (
        "public, max-age=31536000, immutable"
        if filename.startswith(_STATIC_VERSIONED_PREFIX)
        else "no-cache, no-store, must-revalidate"
    )

    headers = {
        "Cache-Control": cache_control,
        "X-F2DC-Project": name,
        "X-F2DC-Source": served_from or "unknown",
    }
    if is_gz:
        headers["Content-Encoding"] = "gzip"

    # FileResponse handles Range/ETag/last-modified for free; we override
    # headers via ``headers=`` below so the no-cache directive sticks even
    # when Starlette adds an ETag.
    return FileResponse(
        path=str(target),
        media_type=content_type,
        headers=headers,
    )


# ---------------------------------------------------------------------------
# DATA PAYLOAD + REST API TREE (the React SPA's fetch surface)
# ---------------------------------------------------------------------------


def _resolve_site_file(name: str, relpath: str) -> tuple[Path, str] | None:
    """Resolve one site file across the same dirs ``serve_site_file`` uses."""
    candidates = (
        (_BUILT_SITES_ROOT / f"f2dc_{name}", "baked-site"),
        (report_site_dir(name), "reports-site"),
        (site_dir(name), "target-site"),
    )
    for candidate_dir, source_label in candidates:
        if not candidate_dir.is_dir():
            continue
        candidate = _safe_join(candidate_dir, relpath)
        if candidate is not None and candidate.is_file():
            return candidate, source_label
    return None


def _payload_response(name: str, relpath: str, *, gz: bool) -> Any:
    resolved = _resolve_site_file(name, relpath)
    if resolved is None:
        raise HTTPException(
            status_code=404,
            detail=f"f2dc payload {relpath!r} not built yet — run a regeneration",
        )
    target, served_from = resolved
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "X-F2DC-Project": name,
        "X-F2DC-Source": served_from,
    }
    media_type = "application/json"
    if gz:
        headers["Content-Encoding"] = "gzip"
    return FileResponse(path=str(target), media_type=media_type, headers=headers)


@router.get("/projects/{name}/data")
async def get_project_data(
    name: str,
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> Any:
    """The ONE data dict as plain JSON (``f2dc-data.json``).

    This is the SPA payload: ``metadata``, ``nodes``, ``lineage``,
    ``columnLineage``, ``erd``, ``tree.byDatabase``, ``readme``, ``health``.
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404, detail=f"f2dc project {name!r} not registered"
        )
    return _payload_response(name, "f2dc-data.json", gz=False)


@router.get("/projects/{name}/data.gz")
async def get_project_data_gz(
    name: str,
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> Any:
    """The gzipped data payload (``f2dc-data.json.gz``).

    Served with ``Content-Encoding: gzip`` so the browser hands the
    decompressed bytes straight to the SPA — no ``DecompressionStream``
    polyfill needed on this endpoint.
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404, detail=f"f2dc project {name!r} not registered"
        )
    return _payload_response(name, "f2dc-data.json.gz", gz=True)


@router.get("/projects/{name}/api/{path:path}")
async def get_project_api_tree(
    name: str,
    path: str,
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> Any:
    """Serve the static REST tree: ``api/v1/{index,lineage,health,…}.json``.

    ``GET /projects/<n>/api/v1/nodes/<id>.json`` is the self-contained
    per-node doc (node record + depends_on + referenced_by + column lineage).
    """
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404, detail=f"f2dc project {name!r} not registered"
        )
    relpath = f"api/{path}"
    resolved = _resolve_site_file(name, relpath)
    if resolved is None:
        raise HTTPException(status_code=404, detail=f"api path {path!r} not found")
    target, served_from = resolved
    return FileResponse(
        path=str(target),
        media_type="application/json",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "X-F2DC-Project": name,
            "X-F2DC-Source": served_from,
        },
    )


# ---------------------------------------------------------------------------
# REGENERATION STATUS + TRIGGERS
# ---------------------------------------------------------------------------

@router.get("/projects/{name}/regen-status")
async def regen_status(
    name: str,
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> dict[str, Any]:
    """In-memory mirror of the f2dc runner state. Polled by the SPA every 2s."""
    return get_runner().get_status(name).to_dict()


@router.post("/projects/{name}/regenerate")
async def regenerate(
    name: str,
    _p: Principal = Depends(require_can_run),
) -> dict[str, Any]:
    """Kick off an f2dc regeneration. Blocks until the build finishes (manual triggers).

    The SPA can also poll ``/regen-status`` while it waits; both paths
    show the same ``state`` / ``error`` / ``build_id``.

    Exception safety. The runner's ``ThreadPoolExecutor`` future
    surfaces *every* exception raised by ``_run_blocking()`` (including
    bugs in the dbt-compile bridge or a missing ``dbt_project.yml`` that
    isn't caught by the runner's ``RegenerationError`` branch). When that
    happened the unhandled exception bubbled out of ``asyncio.wrap_future``
    and Starlette returned a 500 page — which the Traefik ingress in
    front of the pod occasionally surfaced as a 502 to the browser
    (the upstream pool marked the worker unhealthy, and the next request
    to the same Service routed through a fresh pod also had to wait for
    the dbt-compile timeout). We now translate *any* unhandled
    exception into a 200 JSON response with ``state="error"`` matching
    the runner's own contract — never a 5xx, never a 502.
    """
    # Confirm the project is registered first so we surface a clean 404
    # instead of a confusing "no dbt project at /data/projects/<name>"
    # error from the runner.
    summary = await get_registry().get_project(name)
    if summary is None:
        raise HTTPException(
            status_code=404,
            detail=f"f2dc project {name!r} not registered",
        )

    finished_at = datetime.now(timezone.utc)
    try:
        future = get_runner().regenerate(name, trigger="manual")
        status_obj: BuildStatus = await asyncio.wrap_future(future)
    except Exception as exc:  # noqa: BLE001
        # Convert any unhandled exception to a 200 / state=error
        # response so the SPA's poll loop keeps working and the upstream
        # proxy never sees a 5xx (which would surface as a 502 after
        # the connection-pool marks the pod unhealthy).
        logger.exception(
            "f2dc regenerate raised an unhandled exception for %s", name,
        )
        return {
            "name": name,
            "state": "error",
            "started_at": None,
            "finished_at": finished_at.isoformat(),
            "error": f"regenerate crashed: {exc!r}",
            "build_id": None,
        }
    return {
        "name": name,
        "state": status_obj.state,
        "started_at": status_obj.started_at.isoformat() if status_obj.started_at else None,
        "finished_at": status_obj.finished_at.isoformat() if status_obj.finished_at else None,
        "error": status_obj.error,
        "build_id": status_obj.build_id,
    }


# ---------------------------------------------------------------------------
# SETTINGS + SCAN
# ---------------------------------------------------------------------------

_SCHEDULE_KEYS = {"cron", "schedule_enabled", "enabled"}


async def _set_erd_enabled(name: str, erd_enabled: bool) -> "bool | None":
    """Persist the ERD switch. Returns whether it changed, or None if unknown."""
    async with SessionLocal() as session:
        row = (
            await session.execute(
                select(CatalogProject).where(CatalogProject.name == name)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        changed = row.erd_enabled is not erd_enabled
        row.erd_enabled = erd_enabled
        await session.commit()
        return changed


@router.patch("/projects/{name}/settings")
async def patch_settings(
    name: str,
    payload: dict[str, Any],
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Update a catalog project's settings. Only ``erd_enabled`` is accepted.

    ``erd_enabled`` switches the entity-relationship diagram on or off. A
    change starts a rebuild in the background (poll ``/regen-status``) so the
    viewer reflects it without waiting for the next CI sync.

    The Data Catalog has no schedule: it is rebuilt on every CI sync of the
    dbt project and via "Run now". Schedule keys still answer 410 so old
    clients get a clear error.
    """
    if payload and set(payload) <= _SCHEDULE_KEYS:
        raise HTTPException(
            status_code=410,
            detail=(
                "scheduling not applicable — the Data Catalog updates on "
                "every CI/CD sync (and via Run now)"
            ),
        )
    unknown = set(payload) - {"erd_enabled"}
    if unknown or not isinstance(payload.get("erd_enabled"), bool):
        raise HTTPException(
            status_code=422,
            detail="expected {\"erd_enabled\": true|false}",
        )
    erd_enabled: bool = payload["erd_enabled"]

    changed = await _set_erd_enabled(name, erd_enabled)
    if changed is None:
        raise HTTPException(
            status_code=404, detail=f"f2dc project {name!r} not registered"
        )

    rebuilding = False
    if changed:
        try:
            get_runner().regenerate(name, trigger="settings")
            rebuilding = True
        except Exception:  # noqa: BLE001 — the setting is saved either way
            safe_name = name.replace("\r", "").replace("\n", "")
            logger.exception("f2dc rebuild after settings change failed to start for %s", safe_name)
    return {"name": name, "erd_enabled": erd_enabled, "rebuilding": rebuilding}


@router.delete("/projects/{name}")
async def unenroll_project(
    name: str,
    purge_reports: bool = True,
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Unenroll a project from the Data Catalog (registry cleanup).

    Deletes the ``f2dc_projects`` row (builds cascade), the dbt project
    tree under ``/data/projects/<name>`` and, by default,
    ``/data/reports/<name>/f2dc/``. Removing the directory is what makes
    "Remove" stick: the boot/CI filesystem scan only re-registers
    projects that still exist on disk (a later CI sync re-materialises
    the project from its repository). Mirrors the f2dq ``DELETE
    /projects/{name}`` endpoint's shape and semantics.
    """
    result = await get_registry().unenroll(name, purge_reports=purge_reports)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"f2dc project {name!r} not registered",
        )
    return result


@router.post("/projects/{name}/scan")
async def rescan_project(
    name: str,
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Re-walk /data/projects for this name and reconcile the DB row.

    If the project directory disappeared, the registry will disable the
    row; if it's back, the row gets re-enabled.
    """
    diff = await get_registry().sync_with_filesystem()
    summary = await get_registry().get_project(name)
    return {"name": name, "diff": diff, "project": summary}


@router.post("/scan-all")
async def rescan_all(
    _p: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Re-walk /data/projects wholesale and reconcile the DB rows."""
    diff = await get_registry().sync_with_filesystem()
    return {"diff": diff}


# ---------------------------------------------------------------------------
# Recent builds (audit log)
# ---------------------------------------------------------------------------

@router.get("/builds")
async def get_builds(
    limit: int = 50,
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
) -> list[dict[str, Any]]:
    """Last ``limit`` (default 50) ``CatalogBuild`` rows across all f2dc projects."""
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    async with SessionLocal() as session:
        rows = (
            await session.execute(
                select(CatalogBuild)
                .order_by(CatalogBuild.started_at.desc())
                .limit(limit)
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