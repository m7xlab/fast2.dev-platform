"""Structured ERD data from the dbt manifest (no external tools).

Replaces the upstream ``dbdocs.extract.erd`` (which shells out to ``dbterd``)
with a self-contained extractor over ``manifest.json`` + ``catalog.json``:

* **relationships** — a ``relationships`` test (``test_metadata.name``) on a
  column declares a FK to ``to`` (a ``ref(...)``/``source(...)`` expression)
  and ``field`` (the referenced column). This is the authoritative signal.
* **naming convention** — a column named ``<base>_id`` (or ``<base>_key``) that
  references a node named ``<base>`` / ``dim_<base>`` / ``stg_<base>`` /
  ``<base>s`` is flagged as a FK when no explicit test covers it (only used
  when no relationships test was found anywhere in the project).
* **primary keys** — columns covered by both a ``unique`` and a ``not_null``
  test are flagged ``is_primary_key``.

The emitted shape mirrors the upstream ``dbterd`` json target (and the
``dbdocs`` SPA payload) so field names carry over unchanged: nodes carry
``id`` / ``label`` / ``database`` / ``schema_name`` / ``resource_type`` /
``columns``; edges carry ``from_id`` (FK/child side), ``to_id`` (referenced
parent side), ``from_columns`` / ``to_columns``, ``label``,
``relationship_type`` and ``cardinality``.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from .artifacts import NODE_PREFIXES, db_schema

logger = logging.getLogger("f2dc_engine.erd")

_REF_RE = re.compile(
    r"""(?:ref|source)\s*\(\s*['"](?P<first>[^'"]+)['"]\s*"""
    r"""(?:,\s*['"](?P<second>[^'"]+)['"]\s*)?\)"""
)

_FK_TEST = "relationships"

#: Column suffixes that suggest a foreign key in the naming-convention pass.
_FK_SUFFIXES = ("_id", "_key")


class ErdExtractor:
    """Build the ERD payload for one manifest/catalog pair."""

    def __init__(self, manifest: dict, catalog: dict) -> None:
        self.manifest = manifest
        self.catalog = catalog
        self._name_index: dict[str, str] = {}
        self._source_index: dict[tuple[str, str], str] = {}
        self._build_indexes()

    def _build_indexes(self) -> None:
        for uid, node in (self.manifest.get("nodes") or {}).items():
            if str(uid).startswith(NODE_PREFIXES):
                self._name_index.setdefault(str(node.get("name") or ""), uid)
        for uid, src in (self.manifest.get("sources") or {}).items():
            self._name_index.setdefault(str(src.get("name") or ""), uid)
            self._source_index.setdefault(
                (str(src.get("source_name") or ""), str(src.get("name") or "")), uid
            )

    # ----- resolution -----------------------------------------------------

    def _resolve_ref(self, expr: Any) -> Optional[str]:
        """Resolve a ``ref('x')`` / ``source('s','t')`` expression to a unique_id.

        Bare names (some projects write ``to: dim_customers``) resolve through
        the model-name index. Returns ``None`` when nothing matches.
        """
        if not isinstance(expr, str) or not expr.strip():
            return None
        match = _REF_RE.search(expr)
        if match:
            first, second = match.group("first"), match.group("second")
            if second is not None:
                return self._source_index.get((first, second))
            return self._name_index.get(first)
        return self._name_index.get(expr.strip())

    def _match_by_convention(self, base: str) -> Optional[str]:
        """Find the referenced node for a ``<base>_id`` column, by naming convention."""
        for candidate in (base, f"dim_{base}", f"stg_{base}", f"{base}s", base.rstrip("s")):
            if candidate in self._name_index:
                return self._name_index[candidate]
        return None

    # ----- column rows ----------------------------------------------------

    def _entity_columns(self, unique_id: str, entity: dict) -> list[dict]:
        """ERD column rows: catalog types win, manifest supplies description."""
        cat_node = (
            (self.catalog.get("nodes") or {}).get(unique_id)
            or (self.catalog.get("sources") or {}).get(unique_id)
            or {}
        )
        cat_cols = {
            str(k).lower(): v for k, v in (cat_node.get("columns") or {}).items()
        }
        rows = []
        for name, col in (entity.get("columns") or {}).items():
            cat = cat_cols.get(str(name).lower()) or {}
            rows.append(
                {
                    "name": name,
                    "data_type": cat.get("type") or (col or {}).get("data_type") or "",
                    "description": (col or {}).get("description") or "",
                    "is_primary_key": False,
                    "is_foreign_key": False,
                }
            )
        seen = {r["name"].lower() for r in rows}
        for name, cat in cat_cols.items():
            if name not in seen:
                rows.append(
                    {
                        "name": str(cat.get("name") or name),
                        "data_type": cat.get("type") or "",
                        "description": cat.get("description") or "",
                        "is_primary_key": False,
                        "is_foreign_key": False,
                    }
                )
        return rows

    # ----- main -----------------------------------------------------------

    def build(self) -> dict[str, Any]:
        """Return ``{"nodes": [...], "edges": [...], "algo": str}``."""
        erd_nodes: list[dict[str, Any]] = []
        node_by_id: dict[str, dict[str, Any]] = {}

        for collection in ("nodes", "sources"):
            for unique_id, entity in (self.manifest.get(collection) or {}).items():
                if collection == "nodes" and not str(unique_id).startswith(NODE_PREFIXES):
                    continue
                database, schema = db_schema(entity)
                node = {
                    "id": unique_id,
                    "label": entity.get("name") or str(unique_id).split(".")[-1],
                    "database": database,
                    "schema_name": schema,
                    "resource_type": (
                        "source"
                        if str(unique_id).startswith("source.")
                        else str(unique_id).split(".")[0]
                    ),
                    "columns": self._entity_columns(unique_id, entity),
                }
                erd_nodes.append(node)
                node_by_id[unique_id] = node

        # Per-column test counts (unique + not_null both -> primary key).
        pk_hits: dict[str, dict[str, set]] = {}
        edges: list[dict[str, Any]] = []
        seen_edges: set[tuple[str, str, str]] = set()
        fk_covered: set[tuple[str, str]] = set()
        test_uses = 0

        for unique_id, test_node in (self.manifest.get("nodes") or {}).items():
            if not str(unique_id).startswith("test."):
                continue
            metadata = test_node.get("test_metadata") or {}
            test_type = str(metadata.get("name") or "")
            attached = str(test_node.get("attached_node") or "")
            column = str(test_node.get("column_name") or "")
            kwargs = metadata.get("kwargs") or {}
            if not test_type or not attached:
                continue

            if column:
                hits = pk_hits.setdefault(attached, {}).setdefault(column.lower(), set())
                low = test_type.lower()
                if "unique" in low:
                    hits.add("unique")
                if "not_null" in low:
                    hits.add("not_null")
                if "primary" in low:
                    hits.add("primary")

            if test_type != _FK_TEST:
                continue
            to_id = self._resolve_ref(kwargs.get("to"))
            field = str(kwargs.get("field") or "")
            if to_id is None or to_id not in node_by_id or attached not in node_by_id:
                continue
            edge_key = (attached, to_id, column.lower())
            if edge_key in seen_edges:
                continue
            seen_edges.add(edge_key)
            fk_covered.add((attached, column.lower()))
            test_uses += 1
            edges.append(
                {
                    "id": f"e{len(edges)}",
                    "from_id": attached,
                    "to_id": to_id,
                    "from_columns": [column] if column else [],
                    "to_columns": [field] if field else [],
                    "label": "fk",
                    "relationship_type": "many-to-one",
                    "cardinality": "*--1",
                }
            )

        # Naming-convention fallback for uncovered ``<base>_id`` columns.
        convention_uses = 0
        if test_uses == 0:
            for unique_id, node in node_by_id.items():
                for col in node["columns"]:
                    name = str(col.get("name") or "")
                    lower = name.lower()
                    if (unique_id, lower) in fk_covered:
                        continue
                    base = next(
                        (
                            lower[: -len(suffix)]
                            for suffix in _FK_SUFFIXES
                            if lower.endswith(suffix) and len(lower) > len(suffix)
                        ),
                        None,
                    )
                    if not base:
                        continue
                    target = self._match_by_convention(base)
                    if target is None or target == unique_id:
                        continue
                    fk_covered.add((unique_id, lower))
                    convention_uses += 1
                    edges.append(
                        {
                            "id": f"e{len(edges)}",
                            "from_id": unique_id,
                            "to_id": target,
                            "from_columns": [name],
                            "to_columns": [],
                            "label": "fk (naming)",
                            "relationship_type": "many-to-one",
                            "cardinality": "*--1",
                        }
                    )

        # Back-fill FK flags on the from side (mirrors upstream
        # ``_backfill_fk_flags``); PK flags from the unique+not_null hits.
        for edge in edges:
            node = node_by_id.get(edge["from_id"])
            if node is None:
                continue
            fk_cols = {c.lower() for c in edge.get("from_columns") or []}
            for col in node["columns"]:
                if str(col.get("name", "")).lower() in fk_cols:
                    col["is_foreign_key"] = True

        for attached, columns in pk_hits.items():
            node = node_by_id.get(attached)
            if node is None:
                continue
            for col in node["columns"]:
                hits = columns.get(str(col.get("name", "")).lower())
                if hits and ("primary" in hits or {"unique", "not_null"} <= hits):
                    col["is_primary_key"] = True

        algo = (
            "test_relationship"
            if test_uses
            else ("column_naming" if convention_uses else "none")
        )
        return {"nodes": erd_nodes, "edges": edges, "algo": algo}


def build_erd(manifest: dict, catalog: dict) -> dict[str, Any]:
    """Convenience wrapper: ERD payload for one manifest/catalog pair."""
    return ErdExtractor(manifest, catalog).build()
