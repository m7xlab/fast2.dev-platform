"""Loading dbt artifacts (``manifest.json`` / ``catalog.json``) as plain dicts.

Forked from ``dbdocs.core.artifacts`` (MIT, datnguye/dbt-docs) and simplified:
we read the raw JSON directly instead of routing through ``dbterd``'s Pydantic
parser, so the generator has no third-party dependencies beyond ``sqlglot``
(column lineage only) and works across dbt schema versions unchanged.

dbt 1.12 field-name lessons (from the f2dq build) apply here: the manifest
renamed ``raw_sql``/``compiled_sql`` to ``raw_code``/``compiled_code`` — always
use the fallback chain via :func:`raw_sql_of` / :func:`compiled_sql_of`.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("f2dc_engine.artifacts")

#: Bucket label used when a node/source has no database or schema set.
UNKNOWN = "_unknown"

#: unique_id prefixes surfaced as catalog nodes (tests/macros/etc. excluded).
NODE_PREFIXES = ("model.", "seed.", "snapshot.")

#: unique_id prefixes for manifest.nodes entries that carry only code (no columns).
CODE_ONLY_PREFIXES = ("analysis.", "operation.")

#: Manifest collections outside manifest.nodes, mapping id_prefix -> key name.
COLLECTION_ATTRS: dict[str, str] = {
    "metric.": "metrics",
    "semantic_model.": "semantic_models",
    "saved_query.": "saved_queries",
    "unit_test.": "unit_tests",
    "exposure.": "exposures",
}


#: Every manifest collection that holds per-resource dicts keyed by unique_id —
#: the collections :func:`scope_to_project` prunes to the root project's own
#: content.
SCOPED_COLLECTIONS = ("nodes", "sources", *COLLECTION_ATTRS.values())


def project_name_of(manifest: dict) -> "str | None":
    """The root dbt project name (``dbt_project.yml`` ``name:``) from the manifest."""
    metadata = manifest.get("metadata") or {}
    name = metadata.get("project_name") or manifest.get("project_name")
    return str(name) if name else None


def is_project_node(entity: dict, project_name: str) -> bool:
    """True when *entity* is the root project's own content.

    A dbt package is an extension for manipulations, NOT part of the project's
    catalog — every resource coming from an installed package (``dbt_packages/``)
    is excluded at load time. Two signals decide it:

    1. ``package_name`` — every node/source/test/... carries the name of the
       project that authored it; package-owned resources (models, seeds,
       snapshots, sources, collections, tests declared in a package's yml)
       carry the package's name.
    2. ``test_metadata.namespace`` — generic tests *applied* by the project's
       yml but *authored* by a package (``dbt_utils``/``dbt_expectations``/…)
       still carry the project's ``package_name``; the package that owns the
       test macro is recorded as the test's ``namespace``. Those are package
       content too. Core dbt tests (no namespace) and generic tests defined
       inside the root project stay.
    """
    if str(entity.get("package_name") or "") != project_name:
        return False
    namespace = str((entity.get("test_metadata") or {}).get("namespace") or "")
    return not namespace or namespace == project_name


def _prune_entity(entity: Any, kept_ids: set) -> Any:
    """Drop ``depends_on.nodes`` refs outside *kept_ids* (dangling edges)."""
    if not isinstance(entity, dict):
        return entity
    depends = entity.get("depends_on")
    if not isinstance(depends, dict):
        return entity
    parents = depends.get("nodes") or []
    if all(parent in kept_ids for parent in parents):
        return entity
    entity = dict(entity)
    entity["depends_on"] = {
        **depends,
        "nodes": [p for p in parents if p in kept_ids],
    }
    return entity


def scope_to_project(
    manifest: dict, catalog: dict
) -> "tuple[dict[str, Any], dict[str, Any]]":
    """Return ``(manifest, catalog)`` pruned to the root project's own content.

    THE one package filter of the engine — applied once at load time so every
    downstream extractor (nodes/tree, graph, column lineage, ERD, health,
    counts, the data payload and the api tree) inherits it consistently.
    Package-owned resources are dropped outright; parent refs that would
    dangle after the drop (``ref('some_package', 'x')``) are dropped silently
    — no external stub nodes. Fails open (no filtering) when the manifest
    carries no project name.
    """
    project_name = project_name_of(manifest)
    if not project_name:
        logger.warning(
            "manifest metadata has no project_name — package filtering skipped."
        )
        return manifest, catalog

    kept_ids: set = set()
    for key in SCOPED_COLLECTIONS:
        for unique_id, entity in (manifest.get(key) or {}).items():
            if is_project_node(entity, project_name):
                kept_ids.add(unique_id)

    scoped = dict(manifest)
    for key in SCOPED_COLLECTIONS:
        scoped[key] = {
            unique_id: _prune_entity(entity, kept_ids)
            for unique_id, entity in (manifest.get(key) or {}).items()
            if unique_id in kept_ids
        }
    for key in ("parent_map", "child_map"):
        raw = manifest.get(key)
        if isinstance(raw, dict):
            scoped[key] = {
                unique_id: [p for p in (parents or []) if p in kept_ids]
                for unique_id, parents in raw.items()
                if unique_id in kept_ids
            }

    scoped_catalog = dict(catalog)
    for key in ("nodes", "sources"):
        raw = catalog.get(key)
        if isinstance(raw, dict):
            scoped_catalog[key] = {
                unique_id: node
                for unique_id, node in raw.items()
                if unique_id in kept_ids
            }
    return scoped, scoped_catalog


def load_artifacts(target_path: "str | Path") -> "tuple[dict[str, Any], dict[str, Any]]":
    """Return ``(manifest, catalog)`` dicts from a dbt ``target/`` dir.

    ``catalog.json`` is optional (dbt only writes it with a live warehouse
    connection) — a missing/unreadable catalog degrades to an empty dict so
    column lineage falls back to manifest-declared columns only.

    The artifacts are scoped to the root project's own content via
    :func:`scope_to_project` — installed dbt-package resources never reach the
    catalog.
    """
    target = Path(target_path)
    manifest = _read_json(target / "manifest.json")
    if manifest is None:
        raise FileNotFoundError(f"manifest.json not found or unreadable in {target}")
    catalog = _read_json(target / "catalog.json") or {}
    return scope_to_project(manifest, catalog)


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("could not parse %s: %s", path, exc)
        return None


def adapter_type(target_path: "str | Path") -> "str | None":
    """The warehouse adapter (``snowflake``/``bigquery``/…) from manifest metadata.

    Used as the default sqlglot dialect for column-level lineage.
    """
    manifest = _read_json(Path(target_path) / "manifest.json") or {}
    return (manifest.get("metadata") or {}).get("adapter_type")


def db_schema(entity: dict) -> "tuple[str, str]":
    """The ``(database, schema)`` an entity lands in, with safe fallbacks."""
    database = entity.get("database") or UNKNOWN
    schema = entity.get("schema") or UNKNOWN
    return str(database), str(schema)


def node_name(unique_id: str) -> str:
    """The dbt node's short name — the last dotted segment of its unique_id."""
    return str(unique_id).split(".")[-1]


def raw_sql_of(entity: dict) -> str:
    """dbt <=1.x ``raw_sql`` ?? ``raw_code`` fallback chain."""
    return str(entity.get("raw_code") or entity.get("raw_sql") or "")


def compiled_sql_of(entity: dict) -> str:
    """dbt <=1.x ``compiled_sql`` ?? ``compiled_code`` fallback chain."""
    return str(entity.get("compiled_code") or entity.get("compiled_sql") or "")
