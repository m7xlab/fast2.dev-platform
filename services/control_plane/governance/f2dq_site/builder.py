"""f2dq bundled demo site builder.

Renders a small, fast2.dev-themed static dashboard for a dbt project's data
quality surface (test coverage per model, the test catalogue, documentation
coverage) straight from ``target/manifest.json`` — no warehouse, no f2dq run
required. Used by ``governance/scripts/build_local_demo_sites.sh`` to bake the
``/f2dq/built/<demo>`` site at image build time and by the site-builder tests.

The runtime f2dq SPA (``frontend/src/routes/quality/spa``) remains the canonical
quality UI; this builder only produces the bundled static artefact.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .theme import shell, stat

logger = logging.getLogger("f2dq_site.builder")


def _load_manifest(project_dir: Path) -> dict[str, Any]:
    for candidate in (project_dir / "target" / "manifest.json", project_dir / "manifest.json"):
        if candidate.is_file():
            return json.loads(candidate.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"manifest.json not found under {project_dir}")


def _test_rows(manifest: dict[str, Any]) -> list[dict[str, str]]:
    rows = []
    for uid, node in (manifest.get("nodes") or {}).items():
        if not str(uid).startswith("test."):
            continue
        metadata = node.get("test_metadata") or {}
        rows.append(
            {
                "name": node.get("name") or str(uid).split(".")[-1],
                "type": str(metadata.get("name") or "—"),
                "model": str(node.get("attached_node") or "").split(".")[-1] or "—",
                "column": str(node.get("column_name") or "—"),
                "severity": str((node.get("config") or {}).get("severity") or "error"),
            }
        )
    rows.sort(key=lambda r: (r["model"], r["column"], r["name"]))
    return rows


def build(
    project_dir: "str | Path",
    out_dir: "str | Path | None" = None,
    *,
    project_name: "str | None" = None,
    theme: str = "light",
) -> dict[str, Any]:
    """Build the bundled f2dq demo site. Returns a summary dict."""
    project = Path(project_dir).resolve()
    name = project_name or project.name
    out = Path(out_dir) if out_dir else project / "target" / "quality_site"

    manifest = _load_manifest(project)
    nodes = manifest.get("nodes") or {}
    models = {
        uid: node
        for uid, node in nodes.items()
        if str(uid).startswith("model.")
    }
    tests = _test_rows(manifest)

    tests_per_model: dict[str, int] = {}
    for row in tests:
        tests_per_model[row["model"]] = tests_per_model.get(row["model"], 0) + 1

    documented = sum(
        1
        for node in models.values()
        if str(node.get("description") or "").strip()
    )
    columns = sum(len(node.get("columns") or {}) for node in models.values())
    columns_documented = sum(
        1
        for node in models.values()
        for col in (node.get("columns") or {}).values()
        if str((col or {}).get("description") or "").strip()
    )

    # ---- body -----------------------------------------------------------
    parts: list[str] = []
    parts.append(
        '<section class="f2-card">'
        '<div class="f2-row">'
        f"<div><h2>{name}</h2>"
        '<p class="f2-sub">data quality — test coverage &amp; documentation</p></div>'
        '<div class="f2-spacer"></div>'
        '<span class="f2-pill info">f2dq</span>'
        "</div>"
        '<div class="f2-grid">'
        + stat("models", len(models))
        + stat("tests", len(tests))
        + stat("models with tests", len(tests_per_model))
        + stat("models documented", documented)
        + stat("columns", columns)
        + stat("columns documented", columns_documented)
        + "</div></section>"
    )

    # Test coverage per model.
    if tests_per_model:
        cov_rows = "".join(
            f"<tr><td class='f2-mono'>{model}</td><td>{count}</td></tr>"
            for model, count in sorted(tests_per_model.items())
        )
        parts.append(
            '<section class="f2-card"><h2>Test coverage</h2>'
            '<p class="f2-sub">tests attached per model</p>'
            '<table class="f2-table"><thead><tr><th>model</th><th>tests</th></tr></thead>'
            f"<tbody>{cov_rows}</tbody></table></section>"
        )
    else:
        parts.append(
            '<section class="f2-card"><div class="f2-empty"><h3>No tests yet</h3>'
            "<p>add schema tests to the project to see coverage here</p></div></section>"
        )

    # Test catalogue.
    if tests:
        test_rows = "".join(
            "<tr>"
            f"<td class='f2-mono'>{row['name']}</td>"
            f"<td>{row['type']}</td>"
            f"<td class='f2-mono'>{row['model']}</td>"
            f"<td class='f2-mono'>{row['column']}</td>"
            f"<td>{row['severity']}</td>"
            "</tr>"
            for row in tests
        )
        parts.append(
            '<section class="f2-card"><h2>Test catalogue</h2>'
            '<p class="f2-sub">every test defined in the project</p>'
            '<table class="f2-table"><thead><tr><th>test</th><th>type</th>'
            "<th>model</th><th>column</th><th>severity</th></tr></thead>"
            f"<tbody>{test_rows}</tbody></table></section>"
        )

    html = shell(
        title=f"{name} · quality",
        body="\n".join(parts),
        brand_subtitle="data quality",
        active="overview",
        prefix="",
        theme=theme,
    )

    if out.exists():
        for child in out.iterdir():
            if child.is_file():
                child.unlink()
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / "overview.json").write_text(
        json.dumps(
            {
                "project": name,
                "models": len(models),
                "tests": len(tests),
                "models_with_tests": len(tests_per_model),
                "models_documented": documented,
                "columns": columns,
                "columns_documented": columns_documented,
            },
            indent=1,
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    summary = {
        "site_dir": str(out),
        "pages": 1,
        "models": len(models),
        "tests": len(tests),
    }
    logger.info("f2dq demo site built: %s (%s tests)", out, len(tests))
    return summary
