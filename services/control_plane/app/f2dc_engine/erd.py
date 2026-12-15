"""Structured ERD data: entities from the manifest, relationships from dbterd.

Entities (``nodes``) are built from ``manifest.json`` + ``catalog.json`` so the
diagram always lists every model, source, seed and snapshot even when no
relationship is declared. Relationships (``edges``) come from ``dbterd``'s
official ``json`` target (MIT, datnguye/dbterd), run once per algorithm and
merged:

* ``test_relationship`` — ``relationships`` data tests in ``schema.yml``;
* ``model_contract`` — ``foreign_key`` constraints on contracted models;
* ``semantic`` — foreign entities of semantic models that match a primary
  entity of another semantic model.

Edges found by more than one algorithm are kept once; ``algos`` lists every
algorithm that found the edge. Primary keys are flagged from ``unique`` +
``not_null`` tests and from dbterd's own key flags (contract ``primary_key``
constraints, primary semantic entities). Foreign-key flags are back-filled
from the edges.

The emitted shape mirrors upstream ``dbdocs.extract.erd`` (MIT,
datnguye/dbt-docs): nodes carry ``id`` / ``label`` / ``database`` /
``schema_name`` / ``resource_type`` / ``columns``; edges carry ``from_id``
(FK/child side), ``to_id`` (referenced parent side), ``from_columns`` /
``to_columns``, ``label``, ``relationship_type``, ``cardinality`` and
``algos``.

A dbterd failure for one algorithm (for example a manifest its parser does not
accept) is logged and skipped; the catalog build never fails because of the
ERD.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, Optional

from .artifacts import NODE_PREFIXES, db_schema

logger = logging.getLogger("f2dc_engine.erd")

#: dbterd algorithms merged into the one ERD, in display order.
ERD_ALGOS: tuple[str, ...] = ("test_relationship", "model_contract", "semantic")

#: Human-readable name of each algorithm (edge label in the catalog).
ALGO_LABELS: dict[str, str] = {
    "test_relationship": "relationships test",
    "model_contract": "model contract",
    "semantic": "semantic model",
}

#: Resource types passed to dbterd so relations to sources, seeds and
#: snapshots are found, not only model-to-model ones.
_RESOURCE_TYPES = ["model", "source", "seed", "snapshot"]

#: ``(artifacts_dir, algo) -> dbterd json payload``. Swappable in tests.
DbterdRunner = Callable[[Path, str], dict]


def _run_dbterd(artifacts_dir: Path, algo: str) -> dict:
    """Run one dbterd algorithm and return its parsed ``json`` payload."""
    from dbterd.api import DbtErd

    erd = DbtErd(
        target="json",
        algo=algo,
        artifacts_dir=str(artifacts_dir),
        resource_type=list(_RESOURCE_TYPES),
    )
    return json.loads(erd.get_erd())


class ErdExtractor:
    """Build the ERD payload for one manifest/catalog pair."""

    def __init__(
        self,
        manifest: dict,
        catalog: dict,
        artifacts_dir: "Path | None" = None,
        runner: Optional[DbterdRunner] = None,
    ) -> None:
        self.manifest = manifest
        self.catalog = catalog
        self.artifacts_dir = artifacts_dir
        self.runner = runner or _run_dbterd

    # ----- entities -------------------------------------------------------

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

    def _entities(self) -> tuple[list[dict], dict[str, dict]]:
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
        return erd_nodes, node_by_id

    def _flag_tested_primary_keys(self, node_by_id: dict[str, dict]) -> None:
        """Flag columns covered by ``unique`` + ``not_null`` tests as primary keys."""
        hits: dict[str, dict[str, set]] = {}
        for unique_id, test_node in (self.manifest.get("nodes") or {}).items():
            if not str(unique_id).startswith("test."):
                continue
            test_type = str((test_node.get("test_metadata") or {}).get("name") or "").lower()
            attached = str(test_node.get("attached_node") or "")
            column = str(test_node.get("column_name") or "").lower()
            if not test_type or not attached or not column:
                continue
            seen = hits.setdefault(attached, {}).setdefault(column, set())
            if "unique" in test_type:
                seen.add("unique")
            if "not_null" in test_type:
                seen.add("not_null")
            if "primary" in test_type:
                seen.add("primary")
        for attached, columns in hits.items():
            node = node_by_id.get(attached)
            if node is None:
                continue
            for col in node["columns"]:
                found = columns.get(str(col.get("name", "")).lower())
                if found and ("primary" in found or {"unique", "not_null"} <= found):
                    col["is_primary_key"] = True

    # ----- relationships --------------------------------------------------

    @staticmethod
    def _resolve(raw: str, node_ids: set[str], name_to_id: dict[str, str]) -> str:
        if raw in node_ids:
            return raw
        return name_to_id.get(raw, raw)

    def _relationships(
        self, node_by_id: dict[str, dict]
    ) -> tuple[list[dict], list[str], list[str]]:
        """Run every algorithm; return ``(edges, algos_with_edges, failed_algos)``."""
        if self.artifacts_dir is None:
            return [], [], []
        node_ids = set(node_by_id)
        merged: dict[tuple, dict[str, Any]] = {}
        found_by: list[str] = []
        failed: list[str] = []
        for algo in ERD_ALGOS:
            try:
                payload = self.runner(self.artifacts_dir, algo)
            except (Exception, SystemExit) as exc:  # noqa: BLE001 — fail-soft per algo
                reason = (str(exc).splitlines() or [type(exc).__name__])[0][:300]
                logger.warning("ERD: dbterd %s skipped: %s", algo, reason)
                failed.append(algo)
                continue
            raw_nodes = payload.get("nodes") or []
            counts: dict[str, int] = {}
            for n in raw_nodes:
                if n.get("name"):
                    counts[n["name"]] = counts.get(n["name"], 0) + 1
            name_to_id = {
                n["name"]: n["id"] for n in raw_nodes if n.get("name") and counts[n["name"]] == 1
            }
            self._merge_key_flags(raw_nodes, node_by_id)
            hit = False
            for edge in payload.get("edges") or []:
                from_id = self._resolve(str(edge.get("from_id") or ""), node_ids, name_to_id)
                to_id = self._resolve(str(edge.get("to_id") or ""), node_ids, name_to_id)
                if from_id not in node_ids or to_id not in node_ids:
                    continue
                from_cols = [str(c) for c in edge.get("from_columns") or []]
                to_cols = [str(c) for c in edge.get("to_columns") or []]
                key = (
                    from_id,
                    to_id,
                    tuple(sorted(c.lower() for c in from_cols)),
                    tuple(sorted(c.lower() for c in to_cols)),
                )
                hit = True
                existing = merged.get(key)
                if existing is not None:
                    if algo not in existing["algos"]:
                        existing["algos"].append(algo)
                    continue
                merged[key] = {
                    "from_id": from_id,
                    "to_id": to_id,
                    "from_columns": from_cols,
                    "to_columns": to_cols,
                    "relationship_type": edge.get("relationship_type") or "",
                    "cardinality": edge.get("cardinality") or "",
                    "algos": [algo],
                }
            if hit:
                found_by.append(algo)
        edges = []
        for index, edge in enumerate(merged.values()):
            edge["id"] = f"e{index}"
            edge["label"] = ", ".join(ALGO_LABELS[a] for a in edge["algos"])
            edges.append(edge)
        return edges, found_by, failed

    @staticmethod
    def _merge_key_flags(raw_nodes: list[dict], node_by_id: dict[str, dict]) -> None:
        """Carry dbterd's primary-key flags (contracts, semantic entities) over."""
        for raw in raw_nodes:
            node = node_by_id.get(str(raw.get("id") or ""))
            if node is None:
                continue
            pk = {
                str(c.get("name", "")).lower()
                for c in raw.get("columns") or []
                if c.get("is_primary_key")
            }
            if not pk:
                continue
            for col in node["columns"]:
                if str(col.get("name", "")).lower() in pk:
                    col["is_primary_key"] = True

    # ----- main -----------------------------------------------------------

    def build(self) -> dict[str, Any]:
        """Return ``{"nodes", "edges", "algo", "algos", "failed_algos"}``."""
        erd_nodes, node_by_id = self._entities()
        self._flag_tested_primary_keys(node_by_id)
        edges, found_by, failed = self._relationships(node_by_id)
        for edge in edges:
            node = node_by_id.get(edge["from_id"])
            if node is None:
                continue
            fk_cols = {c.lower() for c in edge["from_columns"]}
            for col in node["columns"]:
                if str(col.get("name", "")).lower() in fk_cols:
                    col["is_foreign_key"] = True
        return {
            "nodes": erd_nodes,
            "edges": edges,
            "algo": "+".join(found_by) if found_by else "none",
            "algos": found_by,
            "failed_algos": failed,
        }


def build_erd(
    manifest: dict,
    catalog: dict,
    artifacts_dir: "Path | None" = None,
    *,
    runner: Optional[DbterdRunner] = None,
) -> dict[str, Any]:
    """Convenience wrapper: ERD payload for one manifest/catalog pair.

    ``artifacts_dir`` is the dbt target directory dbterd reads; without it only
    the entities are returned (no relationships).
    """
    return ErdExtractor(manifest, catalog, artifacts_dir, runner).build()
