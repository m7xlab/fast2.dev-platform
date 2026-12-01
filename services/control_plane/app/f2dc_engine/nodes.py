"""Extract the site's ``nodes`` and ``tree`` data from dbt artifacts.

Forked from ``dbdocs.extract.nodes`` (MIT, datnguye/dbt-docs), adapted to plain
manifest/catalog dicts and trimmed to what the f2dc static site renders:

* physical resources (models, seeds, snapshots, sources, analyses, operations)
  get the full display record (columns enriched from the catalog, SQL, macros,
  materialization, per-column tests);
* collection resources (metrics, semantic models, saved queries, unit tests,
  exposures) get a minimal envelope record so lineage links resolve;
* ``build_tree`` groups physical resources into the ``database -> schema`` nav
  tree.

Macros are intentionally excluded: a real project typically has hundreds of
package-vendor macros that would flood the nav.
"""

from __future__ import annotations

import re
from typing import Any

from .artifacts import (
    CODE_ONLY_PREFIXES,
    COLLECTION_ATTRS,
    NODE_PREFIXES,
    compiled_sql_of,
    db_schema,
    node_name,
    raw_sql_of,
)
from .tests_index import build_column_tests_index

#: unique_id prefixes for resources with real database/schema coordinates that
#: belong in the catalog nav tree. Sources live in manifest.sources (not nodes)
#: but share the same naming convention.
_PHYSICAL_PREFIXES = NODE_PREFIXES + CODE_ONLY_PREFIXES + ("source.",)

#: Tuple of id prefixes for the collection attrs (for startswith checks).
_COLLECTION_PREFIXES = tuple(COLLECTION_ATTRS.keys())


def _column_entry(name: str, manifest_column: Any, col_type: str, tests: list) -> dict:
    """One column record. Newlines in the description become ``<br>`` for HTML."""
    description = (manifest_column or {}).get("description") or ""
    return {
        "name": name,
        "type": col_type or "",
        "tags": (manifest_column or {}).get("tags") or [],
        "description": description.replace("\n", "<br>"),
        "tests": tests,
    }


def _columns(model: dict, catalog_node: Any, column_tests: dict) -> list:
    """Build a node's columns: the manifest is the source of truth, the catalog
    enriches it.

    The **manifest** decides which columns are documented and carries their
    metadata (description, tags, ``data_type``); the **catalog** *enriches* — it
    supplies the warehouse-confirmed type and any columns the manifest didn't
    document. Manifest columns come first, in manifest order; catalog-only
    columns are appended afterwards. The catalog lookup is case-insensitive
    (Snowflake upper-cases catalog column names).
    """
    manifest_columns = model.get("columns") or {}
    catalog_columns = (catalog_node or {}).get("columns") or {}
    catalog_by_lower = {str(name).lower(): col for name, col in catalog_columns.items()}

    columns = []
    seen_lower = set()
    for name, manifest_column in manifest_columns.items():
        lower = str(name).lower()
        seen_lower.add(lower)
        catalog_column = catalog_by_lower.get(lower) or {}
        col_type = catalog_column.get("type") or (manifest_column or {}).get("data_type")
        columns.append(
            _column_entry(name, manifest_column, col_type or "", column_tests.get(lower, []))
        )

    for name, catalog_column in catalog_columns.items():
        if str(name).lower() in seen_lower:
            continue
        lower = str(name).lower()
        columns.append(
            _column_entry(
                name, None, catalog_column.get("type") or "", column_tests.get(lower, [])
            )
        )
    return columns


def macros_used(manifest: dict, node: dict) -> list:
    """The macros a node depends on, resolved to ``{name, package, sql}`` dicts.

    Project macros come first (what a reader most wants), then everything else,
    each group name-sorted.
    """
    macros = manifest.get("macros") or {}
    macro_ids = list((node.get("depends_on") or {}).get("macros") or [])
    resolved = []
    for macro_id in macro_ids:
        macro = macros.get(macro_id)
        if macro is None:
            continue
        resolved.append(
            {
                "name": macro.get("name") or node_name(macro_id),
                "package": macro.get("package_name") or "",
                "sql": macro.get("macro_sql") or "",
            }
        )
    project_pkg = node.get("package_name") or ""
    resolved.sort(key=lambda m: (m["package"] != project_pkg, m["package"], m["name"]))
    return resolved


def _catalog_stats(catalog_node: Any) -> dict:
    """Warehouse stats from the catalog node, restricted to ``include=True`` entries."""
    raw = (catalog_node or {}).get("stats") or {}
    return {
        k: {"label": (v or {}).get("label") or k, "value": (v or {}).get("value")}
        for k, v in raw.items()
        if (v or {}).get("include")
    }


def _owner_string(entity: dict) -> str:
    """Resolve the node's owner to a display string (name or email), or empty."""
    owner = entity.get("owner")
    if owner is None:
        return ""
    return str(owner.get("name") or "") or str(owner.get("email") or "")


def _node_record(
    unique_id: str,
    entity: dict,
    catalog_node: Any,
    resource_type: str,
    manifest: dict,
    tests_index: dict,
) -> dict:
    database, schema = db_schema(entity)
    config = entity.get("config") or {}
    contract = entity.get("contract") or {}
    column_tests = tests_index.get(unique_id, {})
    return {
        "id": unique_id,
        "name": entity.get("name") or node_name(unique_id),
        "label": node_name(unique_id),
        "resource_type": resource_type,
        "database": database,
        "schema": schema,
        "package": entity.get("package_name") or "",
        "description": entity.get("description") or "",
        "tags": list(entity.get("tags") or []),
        "relation_name": entity.get("relation_name") or "",
        "columns": _columns(entity, catalog_node, column_tests),
        "language": entity.get("language") or "",
        "raw_code": raw_sql_of(entity),
        "compiled_code": compiled_sql_of(entity),
        "macros": macros_used(manifest, entity),
        "materialization": config.get("materialized") or "",
        "meta": entity.get("meta") or config.get("meta") or {},
        "access": entity.get("access") or "",
        "group": entity.get("group") or "",
        "contract_enforced": bool(contract.get("enforced")),
        "version": entity.get("version") or "",
        "latest_version": entity.get("latest_version") or "",
        "owner": _owner_string(entity),
        "original_file_path": entity.get("original_file_path") or "",
        "patch_path": entity.get("patch_path") or "",
        "stats": _catalog_stats(catalog_node),
    }


def _base_envelope(unique_id: str, entity: dict, resource_type: str) -> dict:
    """Minimal fields common to every node record regardless of type."""
    return {
        "id": unique_id,
        "name": entity.get("name") or node_name(unique_id),
        "label": node_name(unique_id),
        "resource_type": resource_type,
        "package": entity.get("package_name") or "",
        "description": entity.get("description") or "",
        "tags": list(entity.get("tags") or []),
        "meta": entity.get("meta") or {},
        "database": "",
        "schema": "",
        "columns": [],
        "raw_code": "",
        "compiled_code": "",
        "materialization": "",
    }


def build_nodes(manifest: dict, catalog: dict) -> dict:
    """Return the ``nodes`` dict keyed by unique_id.

    Covers every navigable resource type: physical (models, seeds, snapshots,
    sources, analyses, operations) plus minimal envelopes for metrics, semantic
    models, saved queries, unit tests and exposures so lineage links resolve.
    """
    catalog_nodes = catalog.get("nodes") or {}
    catalog_sources = catalog.get("sources") or {}
    tests_index = build_column_tests_index(manifest)
    nodes: dict = {}

    for unique_id, entity in (manifest.get("nodes") or {}).items():
        if str(unique_id).startswith(NODE_PREFIXES):
            resource_type = str(unique_id).split(".")[0]
            nodes[unique_id] = _node_record(
                unique_id,
                entity,
                catalog_nodes.get(unique_id),
                resource_type,
                manifest,
                tests_index,
            )
        elif str(unique_id).startswith(CODE_ONLY_PREFIXES):
            resource_type = str(unique_id).split(".")[0]
            nodes[unique_id] = _node_record(
                unique_id, entity, None, resource_type, manifest, tests_index
            )

    for unique_id, entity in (manifest.get("sources") or {}).items():
        nodes[unique_id] = _node_record(
            unique_id, entity, catalog_sources.get(unique_id), "source", manifest, tests_index
        )

    for prefix, attr in COLLECTION_ATTRS.items():
        resource_type = prefix[:-1]
        for unique_id, entity in (manifest.get(attr) or {}).items():
            if str(unique_id).startswith(prefix):
                nodes[unique_id] = _base_envelope(unique_id, entity, resource_type)

    return nodes


def build_tree(nodes: dict) -> dict:
    """Back-compat re-export — the tree extractor lives in :mod:`f2dc_engine.tree`."""
    from .tree import build_tree as _build_tree

    return _build_tree(nodes)


_ENTITY_REPR = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\(['\"](?P<name>[^'\"]+)['\"]\)$")


def object_name(val: Any) -> str:
    """Return a plain display name for a metric/measure/entity reference."""
    name = getattr(val, "name", None)
    if name is not None:
        return str(name)
    text = str(val)
    match = _ENTITY_REPR.match(text)
    return match.group("name") if match else text
