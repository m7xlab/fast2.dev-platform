"""Dbt-projects console (umbrella page).

Aggregates per-project health for the three layers (dbt mgmt, f2dq, f2dc)
into a single ``/dbt/projects/<name>`` page. Lives in its own router so the
mounts list (``app/main.py``) stays tidy.

The page is themed the same way as the f2dc/f2dq iframe payloads
(``app.services.shared``); it deliberately does NOT embed any of the
upstream SPA shells. It's a standalone HTML page that the operator can
bookmark — useful when the SPA bundle is down or for ops who want a
no-JS view.

The page now reads from the same ``target/manifest.json`` the
single-compile engine produces, plus the in-process compile counter
(``app.routers.dbt_engine._counters_snapshot``) so the operator can see
when the project was last compiled and how many compiles it has had.
The page also exposes a "Run compile now" action button that POSTs to
``/api/dbt/projects/<name>/compile`` — the same endpoint the SPA uses.
"""
from __future__ import annotations

import json
from html import escape
import logging
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse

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

logger = logging.getLogger("control_plane.dbt_projects")
router = APIRouter(prefix="/dbt", tags=["dbt-projects"])


def _safe_read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@router.get("/projects/{name}", response_class=HTMLResponse)
async def project_console(
    name: str,
    _p: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
) -> HTMLResponse:
    """Aggregate ``f2dq`` + ``f2dc`` summaries for one project.

    Renders a themed HTML page that combines:

    * Project meta + path
    * f2dc catalog status (last build, model/column counts)
    * f2dq quality status (last run, alert + drift counts)
    * Quick links to the canonical SPA routes for full views
    * Single-compile action button + last compile stamp.

    The console is intentionally a read-only aggregation. The compile
    action lives at ``POST /api/dbt/projects/<n>/compile`` (admin-gated)
    so a single click triggers ONE dbt invocation that populates both
    layers' caches.
    """
    catalog = await get_catalog_registry().get_project(name)
    quality = await get_quality_registry().get_project(name)
    if catalog is None and quality is None:
        raise HTTPException(
            status_code=404,
            detail=f"dbt project {name!r} not registered in f2dc or f2dq",
        )
    # Use whichever has the path; both registries share ``/data/projects``.
    if catalog is not None:
        project_path = catalog.get("path", "")
        catalog_status = catalog.get("last_status", "never")
        quality_status = (quality or {}).get("last_status", "never") if isinstance(quality, dict) else getattr(quality, "last_status", "never")
        manifest = _safe_read_json(request_manifest_path(name))
    else:
        project_path = (quality or {}).get("path", "") if isinstance(quality, dict) else ""
        catalog_status = "never"
        quality_status = (quality or {}).get("last_status", "never") if isinstance(quality, dict) else "never"
        manifest = None

    # Pull the in-process compile counter (best-effort; the
    # import is lazy so a worker that hasn't started the dbt-engine
    # module yet still renders the page).
    compile_counter: dict[str, Any] = {}
    try:
        from app.routers.dbt_engine import _counters_snapshot

        compile_counter = _counters_snapshot().get(name, {})
    except Exception:  # noqa: BLE001
        compile_counter = {}

    # Embed both summaries as data islands + render a single shell that
    # shows the operator a one-page health view.
    body = _render_dbt_project_console(
        name=name,
        project_path=project_path,
        catalog=catalog,
        quality=quality.to_dict() if hasattr(quality, "to_dict") else (quality or {}),
        compile_counter=compile_counter,
    )
    return HTMLResponse(
        content=body,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


def _render_dbt_project_console(
    *,
    name: str,
    project_path: str,
    catalog: Optional[dict[str, Any]],
    quality: dict[str, Any],
    compile_counter: dict[str, Any],
) -> str:
    from app.services.shared.theme import shell_skeleton, status_pill, stat

    catalog_status = (catalog or {}).get("last_status", "never")
    quality_status = (quality or {}).get("last_status", "never")
    catalog_last = (catalog or {}).get("last_build_at")
    quality_last = (quality or {}).get("last_run_at")
    model_count = (catalog or {}).get("model_count", 0)
    column_count = (catalog or {}).get("column_count", 0)
    has_erd = (catalog or {}).get("has_erd", False)
    alert_count = (quality or {}).get("alert_count", 0)
    schema_drift = (quality or {}).get("schema_drift_count", 0)
    test_count = (quality or {}).get("test_count", 0)
    compile_count = compile_counter.get("compile_count", 0)
    last_compile_at = compile_counter.get("last_compile_at")
    compile_ok = compile_counter.get("last_ok")

    name_html = escape(name)
    path_html = escape(str(project_path))
    body = (
        '<section class="f2-card">'
        '<div class="f2-row">'
        f'<div><h2>{name_html}</h2>'
        f'<p class="f2-sub"><span class="f2-mono">{path_html}</span></p></div>'
        '<div class="f2-spacer"></div>'
        '</div>'
        '<div class="f2-grid" style="margin-top:14px">'
        f'{stat("catalog status", "")}'
        '<div class="f2-stat">'
        '<dt>catalog status</dt>'
        f'<dd>{status_pill(catalog_status)}</dd>'
        '</div>'
        '<div class="f2-stat">'
        '<dt>quality status</dt>'
        f'<dd>{status_pill(quality_status)}</dd>'
        '</div>'
        f'{stat("models", model_count)}'
        f'{stat("columns", column_count)}'
        f'{stat("ERD", "yes" if has_erd else "no")}'
        f'{stat("alerts", alert_count)}'
        f'{stat("schema drifts", schema_drift)}'
        f'{stat("tests", test_count)}'
        '</div>'
        '</section>'
        # Single-compile card. Surfaces the last compile stamp +
        # compile count + the action button. The button is rendered as a
        # plain HTML form so it works without the SPA bundle.
        '<section class="f2-card">'
        '<h2>Single compile</h2>'
        '<p class="f2-sub">One click runs <code>dbt deps</code> + <code>dbt parse</code> '
        'exactly once and invalidates the f2dq + f2dc + dbt cache layers so the next '
        'read populates them from the freshly-written <code>target/</code> artefacts.'
        '</p>'
        '<div class="f2-grid" style="margin-top:14px">'
        f'{stat("compile count", compile_count)}'
        f'{stat("last compile", last_compile_at or "—")}'
        f'{stat("last compile status", "ok" if compile_ok is True else ("error" if compile_ok is False else "never"))}'
        '</div>'
        '<form method="post" action="/api/dbt/projects/'
        f'{name_html}/compile" style="margin-top:14px" data-f2-compile-form>'
        '<button type="submit" class="f2-btn f2-btn-primary">'
        'Run compile now'
        '</button>'
        '</form>'
        '</section>'
        '<section class="f2-card">'
        '<h2>Quick links</h2>'
        '<ul>'
        f'<li>SPA project page: <a href="/dbt/manage/projects/{name_html}">/dbt/manage/projects/{name_html}</a></li>'
        f'<li>Catalog iframe (themed): <a href="/api/f2dc/projects/{name_html}/files/index.html">/api/f2dc/projects/{name_html}/files/index.html</a></li>'
        f'<li>Quality overview (themed): <a href="/api/f2dq/projects/{name_html}/view">/api/f2dq/projects/{name_html}/view</a></li>'
        f'<li>Compile endpoint: <code>POST /api/dbt/projects/{name_html}/compile</code></li>'
        '</ul>'
        '</section>'
        '<section class="f2-card">'
        '<h2>About this view</h2>'
        '<p class="f2-sub">The dbt-projects console aggregates the three '
        'layers (dbt-mgmt, f2dc catalog, f2dq quality) into one themed '
        'page. The compile button above is the single source of truth '
        'for refreshing the per-project artefact set — no upstream SPA '
        'shell is embedded.</p>'
        '</section>'
    )
    return shell_skeleton(
        theme="light",
        title=f"dbt · {name}",
        brand_subtitle="dbt project console",
        body=body,
    )