"""Catalog builder (Stage 8).

Replaces the legacy ``services/governance/catalog/cron_dbt_docs.sh`` and
``dbt-docs-template.yaml`` with an in-process catalog builder.

NOTE: ``dbterd`` is pinned to pydantic<2 in its current releases, so it
is an optional dependency. We import it lazily only when an ERD is
actually requested; module load is unaffected when dbterd is absent.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import sqlglot

logger = logging.getLogger("control_plane.catalog")


def _load_dbterd():
    """Lazily import dbterd (optional dependency)."""
    try:
        import dbterd  # type: ignore
        return dbterd
    except ImportError:
        return None


def _read_manifest(manifest_blob: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key, node in manifest_blob.get("nodes", {}).items():
        if not key.startswith("model."):
            continue
        cols = [
            {"name": cname, "description": (cinfo.get("description") or "")}
            for cname, cinfo in (node.get("columns") or {}).items()
        ]
        out.append(
            {
                "unique_id": node["unique_id"],
                "name": node["name"],
                "schema": node.get("schema"),
                "database": node.get("database"),
                "columns": cols,
                "depends_on": node.get("depends_on", {}).get("nodes", []),
                "sql": node.get("raw_sql") or node.get("compiled_sql") or "",
            }
        )
    return out


def _build_column_lineage(models: list[dict[str, Any]]) -> list[dict[str, str]]:
    edges: list[dict[str, str]] = []
    name_by_unique_id = {m["unique_id"]: m["name"] for m in models}

    for m in models:
        if not m["sql"]:
            continue
        try:
            sqlglot.parse_one(m["sql"], read="bigquery")
        except Exception:  # noqa: BLE001
            continue
        for upstream in m["depends_on"]:
            if upstream in name_by_unique_id:
                for col in m["columns"]:
                    edges.append(
                        {
                            "from": f"{name_by_unique_id[upstream]}.{col['name']}",
                            "to": f"{m['name']}.{col['name']}",
                        }
                    )
    return edges


def _build_erd(models: list[dict[str, Any]]) -> dict[str, Any]:
    tables = [
        {
            "name": m["name"],
            "schema": m.get("schema"),
            "columns": [{"name": c["name"], "description": c["description"]} for c in m["columns"]],
        }
        for m in models
    ]
    dbterd = _load_dbterd()
    if dbterd is None:
        logger.warning("dbterd not installed; ERD rendering skipped")
        return {"nodes": tables, "edges": []}
    try:
        graph = dbterd.erd.create(tables)
        return {"nodes": tables, "edges": graph}
    except Exception as exc:  # noqa: BLE001
        logger.warning("dbterd failed: %s; falling back to raw tables", exc)
        return {
            "nodes": tables,
            "edges": [
                {"from": m["name"], "to": d.split(".")[-1]}
                for m in models
                for d in m["depends_on"]
            ],
        }


def parse_manifest(manifest_json: str) -> list[dict[str, Any]]:
    return _read_manifest(json.loads(manifest_json))


def build_catalog(manifest_json: str, catalog_json: str | None = None) -> dict[str, Any]:
    models = parse_manifest(manifest_json)
    lineage = _build_column_lineage(models)
    erd = _build_erd(models)
    return {
        "models": models,
        "lineage": lineage,
        "erd": erd,
        "catalog_present": catalog_json is not None,
    }


def render_docs_html(manifest_json: str, project_id: str) -> str:
    fork = Path(__file__).resolve().parents[2] / "forks" / "dbt-docs"
    if fork.exists():
        try:
            import sys
            sys.path.insert(0, str(fork))
            from dbt_docs.renderer import render_model_html  # type: ignore

            models = parse_manifest(manifest_json)
            sections = "\n".join(render_model_html(m) for m in models)
            return f"<!doctype html><html><body><h1>{project_id}</h1>{sections}</body></html>"
        except Exception as exc:  # noqa: BLE001
            logger.warning("dbt-docs fork import failed: %s", exc)

    models = parse_manifest(manifest_json)
    rows = "".join(
        f"<tr><td>{m['name']}</td><td>{m['schema']}</td><td>{len(m['columns'])} cols</td></tr>"
        for m in models
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{project_id} — dbt docs</title></head>"
        "<body><h1>" + project_id + "</h1>"
        "<table border=1><thead><tr><th>model</th><th>schema</th><th>columns</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></body></html>"
    )
