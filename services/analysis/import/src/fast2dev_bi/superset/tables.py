"""dbt manifest → tables that should exist as Superset datasets."""
from __future__ import annotations

from typing import Any

SKIP_TYPES = {"test", "analysis", "operation", "snapshot"}


def tables_from_manifest(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """schema.alias → metadata. Skips tests, snapshots, f2dq and ephemeral models."""
    tables: dict[str, dict[str, Any]] = {}
    for node in (manifest.get("nodes") or {}).values():
        resource_type = node.get("resource_type") or ""
        if resource_type in SKIP_TYPES:
            continue
        if resource_type not in {"model", "seed"}:
            continue
        name = node.get("name") or ""
        if "f2dq" in name or node.get("package_name") == "f2dq":
            continue
        materialized = (node.get("config") or {}).get("materialized") or ""
        if materialized == "ephemeral":
            continue
        schema = node.get("schema") or ""
        alias = node.get("alias") or name
        key = f"{schema}.{alias}"
        tables[key] = {
            "name": alias,
            "description": node.get("description") or "",
            "schema": schema,
            "database": node.get("database") or "",
            "resource_type": resource_type,
            "materialized": materialized,
        }
    return tables


def databases_and_schemas(manifest: dict[str, Any]) -> tuple[str, set[str]]:
    databases: set[str] = set()
    schemas: set[str] = set()
    for table in tables_from_manifest(manifest).values():
        if table["database"]:
            databases.add(table["database"])
        if table["schema"]:
            schemas.add(table["schema"])
    if not databases:
        raise ValueError("no database found in manifest.json")
    if len(databases) > 1:
        raise ValueError(f"multiple databases found in manifest.json: {sorted(databases)}")
    return databases.pop(), schemas
