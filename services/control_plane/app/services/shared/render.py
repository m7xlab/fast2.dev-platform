"""Native fast2.dev themed views for the f2dc / f2dq iframe payloads.

Why this module exists
------------------------
The cp-platform image previously iframe-mounted upstream SPA bundles
that we are no longer allowed to embed (own logos, own analytics
trackers, own navigation). The f2dc and f2dq routers serve themed
HTML pages generated from the JSON artefacts the engines produce
(manifest.json, overview.json, monitored.json, etc.).

This module owns the rendering. Two entry points:

* :func:`render_f2dc_page` — themed fallback when ``target/site/`` is
  empty (so the iframe at ``/api/f2dc/projects/<name>/files/index.html``
  stops returning ``{"detail": "file ... not found in site"}``).
* :func:`render_f2dq_page` — themed fast2dev_f2dq overview (the
  page the SPA mounts as the iframe payload on ``/f2dq/<name>/view``).

Both follow the same theme tokens (``app.services.shared.theme``) so
the pages look identical to the SPA shell. This is the
canonical f2dq view; the upstream SPA is no longer embedded.
"""
from __future__ import annotations

import json
import logging
from html import escape
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from app.services.shared.theme import (
    shell_skeleton,
    stat,
    status_pill,
)

_log = logging.getLogger("control_plane.shared.render")


def _read_json(path: Path) -> Optional[Mapping[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# f2dc — themed fork of the upstream dbt-docs catalog view
# ---------------------------------------------------------------------------

def render_f2dc_page(
    *,
    project_name: str,
    project_path: str,
    manifest: Optional[Mapping[str, Any]],
    site_dir: Optional[Path],
    last_build_at: Optional[str],
    last_status: str,
    last_error: Optional[str],
    theme: str = "light",
) -> str:
    """Render a themed f2dc landing page for a single project.

    ``manifest`` is the parsed dbt ``manifest.json`` (catalog
    input). ``site_dir`` is the on-disk location where the upstream
    dbdocs site would have lived — we surface a banner telling the
    operator whether the upstream SPA bundle is available as a fallback
    iframe, but the default render is native.
    """
    model_count = 0
    column_count = 0
    has_erd = False
    if manifest:
        nodes = manifest.get("nodes") or {}
        for key, node in nodes.items():
            if not isinstance(node, Mapping):
                continue
            if node.get("resource_type") == "model":
                model_count += 1
                cols = node.get("columns") or {}
                column_count += len(cols)
        # ERD heuristics — dbt's manifest doesn't carry explicit graphviz
        # data; we treat "models > 0 and at least one model has columns"
        # as sufficient to claim a basic ERD is buildable.
        has_erd = model_count > 0 and column_count > 0

    site_exists = site_dir is not None and site_dir.exists() and any(site_dir.iterdir())

    body_parts: list[str] = []

    # Header card — project meta + status pill + actions.
    body_parts.append(
        '<section class="f2-card">'
        '<div class="f2-row">'
        '<div>'
        f'<h2>{escape(project_name)}</h2>'
        f'<p class="f2-sub"><span class="f2-mono">{escape(project_path)}</span></p>'
        '</div>'
        '<div class="f2-spacer"></div>'
        f'{status_pill(last_status)}'
        '</div>'
    )
    body_parts.append(
        '<div class="f2-grid" style="margin-top:14px">'
        f'{stat("last build", _fmt_date(last_build_at) or "—")}'
        f'{stat("models", model_count)}'
        f'{stat("columns", column_count)}'
        f'{stat("ERD", "yes" if has_erd else "no")}'
        '</div>'
    )
    if last_error:
        body_parts.append(
            '<details class="f2-details" style="margin-top:14px">'
            '<summary>last error</summary>'
            f'<pre class="f2-pre">{escape(last_error)}</pre>'
            '</details>'
        )
    body_parts.append('</section>')

    # Site status banner — informs the operator whether the upstream
    # dbdocs SPA is available (we don't embed it; the SPA is offered as
    # an opt-in "open in new tab" link only).
    if site_exists:
        body_parts.append(
            '<section class="f2-card">'
            '<h2>Upstream site present</h2>'
            '<p class="f2-sub">The legacy dbdocs / dbt-docs SPA bundle is on disk '
            'at <span class="f2-mono">' + escape(str(site_dir)) + '</span>. '
            'fast2.dev no longer embeds it as an iframe — open it in a new tab '
            'via the SPA\'s "Open viewer" button on the project page.</p>'
            '</section>'
        )

    # Forward model list — show up to 20 models, linkable from the SPA.
    if manifest and manifest.get("nodes"):
        rows: list[tuple[str, str, str]] = []
        for key, node in sorted(manifest["nodes"].items()):
            if not isinstance(node, Mapping):
                continue
            if node.get("resource_type") != "model":
                continue
            name = node.get("name") or key.rsplit(".", 1)[-1]
            # crude "status" — populated if dbt ran at least once.
            status = "registered" if node.get("compiled") else "draft"
            last_seen = _fmt_date(node.get("build_time") or node.get("generated_at"))
            rows.append((name, status, last_seen or "—"))
            if len(rows) >= 20:
                break
        if rows:
            table_html = _table_html(rows)
            body_parts.append(
                '<section class="f2-card">'
                f'<h2>Models</h2>'
                f'<p class="f2-sub">Showing up to 20 of {model_count} total</p>'
                f'{table_html}'
                '</section>'
            )

    body_parts.append(
        '<section class="f2-card">'
        '<h2>About this view</h2>'
        '<p class="f2-sub">fast2.dev ships a native data catalog engine '
        '(<strong>fast2dc</strong>) inside the control-plane image. '
        'The engine reads <code>target/manifest.json</code> and renders '
        'model, column, and lineage views in the fast2.dev theme — no '
        'upstream fork, no telemetry. The native page above is the only '
        'canonical surface; no upstream React Flow SPA is embedded.</p>'
        '</section>'
    )

    return shell_skeleton(
        theme=theme,
        title=f"f2dc · {project_name}",
        brand_subtitle="Data Catalog",
        body="\n".join(body_parts),
    )


def render_f2dc_empty(*, project_name: str, project_path: str, theme: str = "light") -> str:
    """Empty-state shell for f2dc — used when ``target/site/`` doesn't exist."""
    body = (
        '<section class="f2-empty">'
        '<h3>Catalog not built yet</h3>'
        f'<p>The site for <span class="f2-mono">{escape(project_name)}</span> '
        'has not been generated. Trigger a build from the SPA project page '
        '(Run now → "Build now").</p>'
        f'<p class="f2-sub">Project root: <span class="f2-mono">{escape(project_path)}</span></p>'
        '</section>'
    )
    return shell_skeleton(
        theme=theme,
        title=f"f2dc · {project_name} (empty)",
        brand_subtitle="Data Catalog",
        body=body,
    )


# ---------------------------------------------------------------------------
# f2dq — themed fast2dev_f2dq overview
# ---------------------------------------------------------------------------

def render_f2dq_page(
    *,
    project_name: str,
    project_path: str,
    last_run_at: Optional[str],
    last_status: str,
    last_error: Optional[str],
    overview: Optional[Mapping[str, Any]] = None,
    monitored: Optional[Mapping[str, Any]] = None,
    schema_changes: Optional[Mapping[str, Any]] = None,
    alerts: Optional[Mapping[str, Any]] = None,
    tests_history: Optional[Mapping[str, Any]] = None,
    table_samples: Optional[Mapping[str, Any]] = None,
    metadata: Optional[Mapping[str, Any]] = None,
    regen_url: Optional[str] = None,
    theme: str = "light",
) -> str:
    """Render a themed fast2dev_f2dq overview for a single project.

    All eight engine artefacts are accepted as optional ``Optional[Mapping]``
    parameters; we render one themed panel per artefact. When an artefact
    is ``None`` or empty we render a compact empty-state card so the SPA
    operator can tell at a glance which artefacts still need a regen.

    Panel → artefact map (replaces the previous "overview +
    monitored only" view):

      * ``overview``         → overview panel (top tables from
                                ``overview.json::tables``)
      * ``schema_changes``   → schema-drift panel (diff rows from
                                ``schema_changes.json``)
      * ``alerts``           → alerts panel (top N from
                                ``alerts.json::alerts``)
      * ``monitored``        → KPI tiles (row count, freshness score,
                                etc. from ``monitored.json``)
      * ``table_samples``    → sample-rows panel (from
                                ``table_samples.json::samples``)
      * ``tests_history``    → tests panel (from
                                ``tests_history.json::tests``)
      * ``metadata``         → engine info (project_name, generated_at,
                                manifest_ok, etc. from
                                ``metadata.json``)

    ``regen_url`` (when not ``None``) is the SPA-side path that triggers
    ``POST /api/f2dq/projects/{name}/generate``. We render a "Run a regen
    to populate" empty-state card when no ``overview.json`` exists, and
    that card carries a button pointing at the registry.

    Telemetry off by construction: the renderer imports nothing, makes no
    HTTP calls, and never touches a templating engine. Output is a single
    self-contained HTML string with inline CSS — same shape as the
    f2dc empty state.
    """
    parts: list[str] = []

    # Header card (project meta + last-run + last-error + KPI tiles).
    has_any_artefact = any(
        isinstance(payload, Mapping) and payload
        for payload in (
            overview,
            monitored,
            schema_changes,
            alerts,
            tests_history,
            table_samples,
            metadata,
        )
    )
    tables_count = _count(overview, "tables") or _count(monitored, "monitored")
    parts.append(
        '<section class="f2-card">'
        '<div class="f2-row">'
        '<div>'
        f'<h2>{escape(project_name)}</h2>'
        f'<p class="f2-sub"><span class="f2-mono">{escape(project_path)}</span></p>'
        '</div>'
        '<div class="f2-spacer"></div>'
        f'{status_pill(last_status)}'
        '</div>'
        '<div class="f2-grid" style="margin-top:14px">'
        f'{stat("last run", _fmt_date(last_run_at) or "—")}'
        f'{stat("tables monitored", tables_count or 0)}'
        f'{stat("alerts", _count(alerts, "alerts") or _count(overview, "alerts") or 0)}'
        f'{stat("schema drifts", _count(overview, "schema_drifts") or _count(schema_changes, "schema_changes") or 0)}'
        '</div>'
    )
    if last_error:
        parts.append(
            '<details class="f2-details" style="margin-top:14px">'
            '<summary>last error</summary>'
            f'<pre class="f2-pre">{escape(last_error)}</pre>'
            '</details>'
        )
    parts.append('</section>')

    # Empty-state banner — when no artefacts exist yet, surface a CTA
    # that points at the manual-regen endpoint so the SPA operator
    # can populate the panel set with one click.
    if not has_any_artefact:
        button_html = ""
        if regen_url:
            button_html = (
                '<p style="margin-top:14px">'
                f'<a class="f2-btn" href="{escape(regen_url, quote=True)}">'
                'Run a regen to populate'
                '</a>'
                '</p>'
            )
        parts.append(
            '<section class="f2-empty">'
            '<h3>No overview yet</h3>'
            '<p>fast2dev_f2dq hasn\'t generated any artefacts for this '
            'project. Run "Regenerate" from the SPA project page — the '
            'in-process f2dq engine will populate every panel below.</p>'
            f'{button_html}'
            '</section>'
        )

    # --- Overview panel: top tables from overview.json ------------------
    rows = _overview_table_rows(overview)
    if rows:
        parts.append(
            '<section class="f2-card">'
            '<h2>Overview — tables</h2>'
            f'<p class="f2-sub">Showing up to 20 of {len(rows)} total</p>'
            f'{_table_html(rows[:20])}'
            '</section>'
        )

    # --- Monitored panel: KPI tiles from monitored.json -----------------
    monitored_panel = _monitored_kpi_tiles(monitored)
    if monitored_panel:
        parts.append(
            '<section class="f2-card">'
            '<h2>Monitored — KPI tiles</h2>'
            f'<div class="f2-grid">{monitored_panel}</div>'
            '</section>'
        )

    # --- Alerts panel: top N from alerts.json ---------------------------
    alerts_rows = _alerts_rows(alerts or overview)
    if alerts_rows:
        parts.append(
            '<section class="f2-card">'
            '<h2>Alerts</h2>'
            f'<p class="f2-sub">Showing top {len(alerts_rows[:10])} alerts</p>'
            f'{_alerts_table_html(alerts_rows[:10])}'
            '</section>'
        )
    else:
        # Even when empty, render a small panel so the SPA operator sees
        # the panel exists and is wired up.
        parts.append(
            '<section class="f2-card">'
            '<h2>Alerts</h2>'
            '<p class="f2-sub">No active alerts</p>'
            '</section>'
        )

    # --- Schema changes panel: diffs from schema_changes.json -----------
    schema_rows = _schema_change_rows(schema_changes)
    if schema_rows:
        parts.append(
            '<section class="f2-card">'
            '<h2>Schema drift</h2>'
            f'<p class="f2-sub">{len(schema_rows)} change(s) detected</p>'
            f'{_schema_change_table_html(schema_rows[:20])}'
            '</section>'
        )

    # --- Tests history panel: tests list from tests_history.json --------
    test_rows = _tests_rows(tests_history)
    if test_rows:
        parts.append(
            '<section class="f2-card">'
            '<h2>Tests</h2>'
            f'<p class="f2-sub">Showing up to 20 of {len(test_rows)} total</p>'
            f'{_tests_table_html(test_rows[:20])}'
            '</section>'
        )

    # --- Table samples panel: sample rows from table_samples.json ------
    sample_rows = _table_sample_rows(table_samples)
    if sample_rows:
        parts.append(
            '<section class="f2-card">'
            '<h2>Table samples</h2>'
            f'<p class="f2-sub">{len(sample_rows)} row(s) captured</p>'
            f'{_table_sample_table_html(sample_rows[:10])}'
            '</section>'
        )

    # --- Engine metadata panel: which engine wrote these artefacts -------
    meta_panel = _metadata_panel(metadata)
    if meta_panel:
        parts.append(meta_panel)

    parts.append(
        '<section class="f2-card">'
        '<h2>About this view</h2>'
        '<p class="f2-sub">fast2.dev ships a native data quality engine '
        '(<strong>fast2dev_f2dq</strong>) inside the control-plane image. '
        'The engine reads <code>target/manifest.json</code> and produces '
        'every JSON artefact the SPA renders here — no upstream fork, no '
        'telemetry, no third-party macros compiled against dbt 1.10+. '
        'The native page above is the only canonical surface.</p>'
        '</section>'
    )

    return shell_skeleton(
        theme=theme,
        title=f"f2dq · {project_name}",
        brand_subtitle="Data Quality",
        body="\n".join(parts),
    )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _table_html(rows: list[tuple[str, str, str]]) -> str:
    body_rows = "\n".join(
        "<tr>"
        f"<td>{escape(name)}</td>"
        f"<td>{status_pill(status)}</td>"
        f"<td>{escape(last_seen)}</td>"
        "</tr>"
        for name, status, last_seen in rows
    )
    return (
        '<table class="f2-table">'
        "<thead><tr><th>name</th><th>status</th><th>last seen</th></tr></thead>"
        f"<tbody>{body_rows}</tbody>"
        "</table>"
    )


def _overview_table_rows(overview: Optional[Mapping[str, Any]]) -> list[tuple[str, str, str]]:
    """Extract a (name, status, last_seen) row list from an overview payload.

    The fast2dev_f2dq overview shape is documented in app.f2dq_engine.overview.
    Older payloads used to drift across versions; the new shape is
    different keys); we tolerate all the known shapes by duck-typing
    and returning the first non-empty match.
    """
    if not overview:
        return []
    candidates: list[Any] = []
    for k in ("tables", "monitored_tables", "anomalies"):
        v = overview.get(k)
        if isinstance(v, list):
            candidates = v
            break
        if isinstance(v, dict):
            candidates = list(v.values())
            break
    rows: list[tuple[str, str, str]] = []
    for entry in candidates:
        if not isinstance(entry, Mapping):
            continue
        name = entry.get("table_name") or entry.get("name") or entry.get("model_name") or "?"
        status = (
            entry.get("status")
            or entry.get("alert_severity")
            or ("alerts" if entry.get("alerts") else "ok")
        )
        last_seen = _fmt_date(
            entry.get("last_run_time")
            or entry.get("last_seen")
            or entry.get("time")
        )
        rows.append((name, status, last_seen or "—"))
    return rows


def _count(payload: Optional[Mapping[str, Any]], key: str) -> int:
    if not payload:
        return 0
    val = payload.get(key)
    if isinstance(val, list):
        return len(val)
    if isinstance(val, dict):
        return len(val)
    return 0


def _fmt_date(value: Any) -> str:
    """Format an ISO-8601 string as ``YYYY-MM-DD HH:MM UTC`` (truncated)."""
    if not value:
        return ""
    s = str(value)
    if "T" in s:
        s = s.replace("T", " ")
    if len(s) >= 16:
        s = s[:16]
    return s + " UTC" if s else ""


# ---------------------------------------------------------------------------
# Additional panel renderers
# ---------------------------------------------------------------------------
#
# Each renderer takes a parsed JSON payload (or ``None``) and returns an
# HTML string for its panel. We split them out of ``render_f2dq_page`` so
# the per-panel logic is unit-testable without spinning up FastAPI + the
# whole shell_skeleton.

def _monitored_kpi_tiles(monitored: Optional[Mapping[str, Any]]) -> str:
    """Render KPI tiles from a parsed ``monitored.json`` payload.

    We surface:

    * aggregate row count (sum of every entry's ``row_count``)
    * median freshness score (across all entries)
    * freshness-seconds mean
    * entry count

    When the payload is missing or empty we return ``""`` so the
    caller suppresses the panel entirely (vs. rendering an empty
    card).
    """
    if not monitored:
        return ""
    entries = _list_from(monitored, ("monitored", "tables", "monitored_tables"))
    if not entries:
        return ""
    row_counts: list[int] = []
    freshness_scores: list[float] = []
    freshness_secs: list[int] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        rc = entry.get("row_count")
        if isinstance(rc, (int, float)):
            row_counts.append(int(rc))
        score = entry.get("freshness_score")
        if isinstance(score, (int, float)):
            freshness_scores.append(float(score))
        secs = entry.get("freshness")
        if isinstance(secs, (int, float)):
            freshness_secs.append(int(secs))
    if not (row_counts or freshness_scores or freshness_secs):
        return ""

    def _median(values: Sequence[float]) -> Optional[float]:
        if not values:
            return None
        s = sorted(values)
        n = len(s)
        if n % 2 == 1:
            return float(s[n // 2])
        return (s[n // 2 - 1] + s[n // 2]) / 2

    def _human_seconds(s: Optional[float]) -> str:
        if s is None:
            return "—"
        s_int = int(s)
        if s_int < 60:
            return f"{s_int}s"
        if s_int < 3600:
            return f"{s_int // 60}m"
        if s_int < 86_400:
            return f"{s_int // 3600}h"
        return f"{s_int // 86_400}d"

    return (
        f'{stat("rows (total)", sum(row_counts) if row_counts else "—")}'
        f'{stat("freshness median", _median(freshness_scores) or "—")}'
        f'{stat("freshness age", _human_seconds(_median(freshness_secs)))}'
        f'{stat("monitored entries", len(entries))}'
    )


def _alerts_rows(payload: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the alerts list from an alerts/overview payload.

    Reads ``payload["alerts"]`` first, then falls back to ``anomalies``
    / ``metrics`` so we tolerate the historic aliases.
    """
    if not isinstance(payload, Mapping):
        return []
    for key in ("alerts", "anomalies", "metrics"):
        v = payload.get(key)
        if isinstance(v, list):
            return [item for item in v if isinstance(item, Mapping)]
    return []


def _alerts_table_html(rows: Sequence[Mapping[str, Any]]) -> str:
    body_rows = "\n".join(
        "<tr>"
        f"<td>{escape(str(row.get('time') or row.get('detected_at') or '—'))}</td>"
        f"<td>{status_pill(str(row.get('severity') or row.get('status') or 'warn'))}</td>"
        f"<td>{escape(str(row.get('table') or row.get('model') or row.get('name') or '—'))}</td>"
        f"<td>{escape(str(row.get('description') or row.get('metric') or '—'))}</td>"
        "</tr>"
        for row in rows
    )
    return (
        '<table class="f2-table">'
        "<thead><tr><th>time</th><th>severity</th><th>table</th><th>description</th></tr></thead>"
        f"<tbody>{body_rows}</tbody>"
        "</table>"
    )


def _schema_change_rows(payload: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    for key in ("schema_changes", "drifts", "changes"):
        v = payload.get(key)
        if isinstance(v, list):
            return [item for item in v if isinstance(item, Mapping)]
    return []


def _schema_change_table_html(rows: Sequence[Mapping[str, Any]]) -> str:
    body_rows = "\n".join(
        "<tr>"
        f"<td>{escape(str(row.get('table') or row.get('name') or '—'))}</td>"
        f"<td>{escape(str(row.get('column') or '—'))}</td>"
        f"<td>{status_pill(str(row.get('change_type') or 'unknown'))}</td>"
        f"<td>{escape(str(row.get('old_data_type') or '—'))}</td>"
        f"<td>{escape(str(row.get('data_type') or '—'))}</td>"
        "</tr>"
        for row in rows
    )
    return (
        '<table class="f2-table">'
        "<thead><tr><th>table</th><th>column</th><th>change</th>"
        "<th>old type</th><th>new type</th></tr></thead>"
        f"<tbody>{body_rows}</tbody>"
        "</table>"
    )


def _tests_rows(payload: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    for key in ("tests", "results", "test_history", "history"):
        v = payload.get(key)
        if isinstance(v, list):
            return [item for item in v if isinstance(item, Mapping)]
    return []


def _tests_table_html(rows: Sequence[Mapping[str, Any]]) -> str:
    body_rows = "\n".join(
        "<tr>"
        f"<td>{escape(str(row.get('name') or row.get('test_name') or row.get('unique_id') or '—'))}</td>"
        f"<td>{escape(str(row.get('model') or '—'))}</td>"
        f"<td>{escape(str(row.get('column_name') or '—'))}</td>"
        f"<td>{status_pill(str(row.get('status') or 'unknown'))}</td>"
        f"<td>{escape(_fmt_date(row.get('last_run_time')) or '—')}</td>"
        "</tr>"
        for row in rows
    )
    return (
        '<table class="f2-table">'
        "<thead><tr><th>test</th><th>model</th><th>column</th>"
        "<th>status</th><th>last run</th></tr></thead>"
        f"<tbody>{body_rows}</tbody>"
        "</table>"
    )


def _table_sample_rows(payload: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    for key in ("samples", "rows", "data"):
        v = payload.get(key)
        if isinstance(v, list):
            return [item for item in v if isinstance(item, Mapping)]
    return []


def _table_sample_table_html(rows: Sequence[Mapping[str, Any]]) -> str:
    """Render sample rows.

    Each row entry can be either ``{"table": ..., "rows": [...]}`` (a
    table-scoped bundle) or a flat row dict. We duck-type the first
    non-empty list-of-dicts that fits each entry.
    """
    body_rows: list[str] = []
    for entry in rows:
        if not isinstance(entry, Mapping):
            continue
        table = entry.get("table") or entry.get("name") or "?"
        # Try nested rows list first.
        inner = entry.get("rows")
        if isinstance(inner, list) and inner:
            for r in inner[:3]:
                if not isinstance(r, Mapping):
                    continue
                vals = ", ".join(
                    f"{k}={escape(str(v)[:40])}" for k, v in list(r.items())[:4]
                )
                body_rows.append(
                    "<tr>"
                    f"<td>{escape(str(table))}</td>"
                    f"<td><code class=\"f2-mono\">{escape(vals or '—')}</code></td>"
                    "</tr>"
                )
            continue
        # Otherwise render the entry itself as a single row.
        vals = ", ".join(
            f"{k}={escape(str(v)[:40])}" for k, v in list(entry.items())[:4]
        )
        body_rows.append(
            "<tr>"
            f"<td>{escape(str(table))}</td>"
            f"<td><code class=\"f2-mono\">{escape(vals or '—')}</code></td>"
            "</tr>"
        )
    return (
        '<table class="f2-table">'
        "<thead><tr><th>table</th><th>sample</th></tr></thead>"
        f"<tbody>{chr(10).join(body_rows)}</tbody>"
        "</table>"
    )


def _metadata_panel(payload: Optional[Mapping[str, Any]]) -> str:
    """Render an engine-info card from ``metadata.json``.

    We surface the engine version, project name, project dir, generated_at
    timestamps, manifest_ok + manifest_error. The card is intentionally
    short — operators who want every field can hit
    ``/api/f2dq/projects/<name>/manifest`` for the raw payload.
    """
    if not isinstance(payload, Mapping) or not payload:
        return ""
    rows: list[tuple[str, str]] = []
    for label, key in (
        ("engine", "engine"),
        ("version", "f2dq_version"),
        ("project", "project"),
        ("project dir", "project_dir"),
        ("generated at", "generated_at"),
        ("duration", "duration_seconds"),
        ("manifest models", "manifest_models"),
        ("manifest tests", "manifest_tests"),
        ("manifest ok", "manifest_ok"),
    ):
        if key in payload:
            v = payload.get(key)
            if isinstance(v, bool):
                v = "yes" if v else "no"
            elif v is None:
                v = "—"
            elif key == "generated_at":
                v = _fmt_date(v) or "—"
            elif key == "duration_seconds" and isinstance(v, (int, float)):
                v = f"{float(v):.3f}s"
            rows.append((label, str(v)))
    if not rows:
        return ""
    body_rows = "\n".join(
        "<tr>"
        f"<td>{escape(label)}</td>"
        f"<td><code class=\"f2-mono\">{escape(str(value))}</code></td>"
        "</tr>"
        for label, value in rows
    )
    manifest_error = payload.get("manifest_error")
    error_html = ""
    if isinstance(manifest_error, str) and manifest_error:
        error_html = (
            '<p class="f2-sub" style="margin-top:8px">'
            f'<strong>manifest error:</strong> '
            f'<code class="f2-mono">{escape(manifest_error)}</code></p>'
        )
    return (
        '<section class="f2-card">'
        '<h2>Engine</h2>'
        f'<table class="f2-table"><tbody>{body_rows}</tbody></table>'
        f'{error_html}'
        '</section>'
    )


def _list_from(
    payload: Mapping[str, Any], keys: Iterable[str]
) -> list[Any]:
    """Return the first list-shaped value at any of the ``keys``.

    Falls back to ``list(payload.values())`` when no key matches and
    every value is a Mapping (historic duck-typed payloads
    nested tables under the payload key directly).
    """
    for k in keys:
        v = payload.get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            return list(v.values())
    # last-ditch: return the first non-empty list value found
    for v in payload.values():
        if isinstance(v, list):
            return v
    return []