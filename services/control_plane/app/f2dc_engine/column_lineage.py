"""Column-level lineage: trace each model column back to its source columns.

Forked from ``dbdocs.extract.column_lineage`` (MIT, datnguye/dbt-docs), adapted
to plain ``manifest.json``/``catalog.json`` dicts and the dbt 1.12 field names
(``compiled_code``/``raw_code`` with the ``compiled_sql``/``raw_sql`` fallback
chain). The heavy lifting lives in :mod:`f2dc_engine.sqlglot_lineage` (a
self-contained lineage builder over sqlglot's optimizer).

For every model we parse its **compiled** SQL with sqlglot, qualify it against a
schema built from the dbt catalog (so ``SELECT *`` and unqualified columns
resolve), then walk each output column's lineage tree to its leaf table columns
and map those tables back to dbt unique_ids.

Design: **fail-soft per model.** A single model with SQL sqlglot can't parse
must never sink the whole build — it's caught, logged, and skipped, and the run
reports how many were skipped.
"""

from __future__ import annotations

import logging
from typing import Any, Iterator

from sqlglot import exp
from sqlglot.errors import SqlglotError

from .artifacts import (
    COLLECTION_ATTRS,
    compiled_sql_of,
    db_schema,
    node_name,
)
from .sqlglot_lineage import Node, lineage, prepare_scope

logger = logging.getLogger("f2dc_engine.column_lineage")

#: dbt adapter_type -> sqlglot dialect, when the names differ. Most match 1:1.
_DIALECT_ALIASES = {
    "databricks": "spark",
}

#: Errors a single model's lineage may raise that must not sink the whole run.
_MODEL_ERRORS = (SqlglotError, KeyError, ValueError, AttributeError, TypeError, RecursionError)


def _to_dialect(adapter_type: "str | None") -> "str | None":
    if not adapter_type:
        return None
    return _DIALECT_ALIASES.get(adapter_type, adapter_type)


def _map_table(table: exp.Table, relation_to_node: dict) -> "str | None":
    """Map a sqlglot ``Table`` to a dbt unique_id via the relation index."""
    candidates = [
        f"{table.catalog}.{table.db}.{table.name}",
        f"{table.db}.{table.name}",
        table.name,
    ]
    for candidate in candidates:
        mapped = relation_to_node.get(candidate.lower().strip("."))
        if mapped:
            return mapped
    return None


def _leaf_columns(root: Node, relation_to_node: dict) -> list:
    """Collect distinct upstream ``{node, column}`` leaves of a lineage tree.

    A leaf is a node whose source is a real ``Table`` (not a CTE/subquery scope)
    that maps back to a dbt node. The root itself is skipped.
    """
    seen = set()
    upstream = []
    for node in root.walk():
        if node is root:
            continue
        source = node.source
        if not isinstance(source, exp.Table):
            continue
        mapped = _map_table(source, relation_to_node)
        if mapped is None:
            continue
        column = node_name(node.name)
        key = (mapped, column)
        if key in seen:
            continue
        seen.add(key)
        upstream.append({"node": mapped, "column": column})
    return upstream


def _extract_model_columns(
    unique_id: str,
    compiled: str,
    output_columns: list,
    schema: dict,
    dialect: "str | None",
    relation_to_node: dict,
) -> dict:
    """Trace every output column of one model to its upstream columns.

    Builds the scope once per model — qualify is the expensive part and is
    identical for every column — then traces each column against it.
    """
    out: dict = {}
    scope = prepare_scope(compiled, schema=schema, dialect=dialect)
    for column in output_columns:
        try:
            root = lineage(column, compiled, dialect=dialect, scope=scope)
        except _MODEL_ERRORS:
            # One unresolvable column shouldn't drop the rest of the model.
            continue
        upstream = _leaf_columns(root, relation_to_node)
        if upstream:
            out[f"{unique_id}.{column}"] = upstream
    return out


class ColumnLineageExtractor:
    """Build the ``columnLineage`` map for a dbt project's models.

    The output maps a fully-qualified output column to the upstream columns it is
    derived from::

        {"model.shop.customers.customer_id": [{"node": "model.shop.stg_customers",
                                               "column": "customer_id"}, ...]}
    """

    def __init__(
        self,
        manifest: dict[str, Any],
        catalog: dict[str, Any],
        dialect: "str | None" = None,
    ) -> None:
        self.manifest = manifest
        self.catalog = catalog
        self.dialect = _to_dialect(dialect)
        self.schema = self._schema_from_catalog()
        # Map a lower-cased ``db.schema.table`` relation back to its unique_id.
        self._relation_to_node = self._relation_index()
        # NOTE every model dropped from extraction is COUNTED here — the run
        # must never report ``skipped: 0`` while models were omitted. The
        # counters are split by cause: no compiled SQL (the compile step
        # excluded/failed the model) vs. unparseable SQL vs. no known columns.
        self.skipped_uncompiled = 0
        self.skipped_unparsed = 0
        self.skipped_no_columns = 0

    @property
    def skipped(self) -> int:
        """Total models omitted from extraction — never silently zero."""
        return (
            self.skipped_uncompiled
            + self.skipped_unparsed
            + self.skipped_no_columns
        )

    def extract(self) -> dict:
        """Return the ``columnLineage`` map across all models (fail-soft)."""
        result: dict = {}
        for unique_id, compiled, output_columns in self._work_items():
            try:
                result.update(
                    _extract_model_columns(
                        unique_id,
                        compiled,
                        output_columns,
                        self.schema,
                        self.dialect,
                        self._relation_to_node,
                    )
                )
            except _MODEL_ERRORS as exc:
                self.skipped_unparsed += 1
                logger.warning(
                    "column lineage skipped for %s: %s", node_name(unique_id), exc
                )
        if self.skipped:
            logger.info(
                "column lineage: %s model(s) skipped (%s without compiled SQL, "
                "%s unparseable, %s with no known columns).",
                self.skipped,
                self.skipped_uncompiled,
                self.skipped_unparsed,
                self.skipped_no_columns,
            )
        return result

    def _work_items(self) -> Iterator[tuple[str, str, list]]:
        """Yield ``(unique_id, compiled_sql, output_columns)`` per model.

        Only models with compiled SQL and at least one known output column are
        traced. dbt 1.12 field names (``compiled_code``) fall back to the old
        ``compiled_sql`` so pre-1.12 manifests keep working.

        NOTE every model skipped here is COUNTED (``skipped_uncompiled`` /
        ``skipped_no_columns``) so the run can never report ``skipped: 0``
        while models were silently dropped.
        """
        for unique_id, model in (self.manifest.get("nodes") or {}).items():
            if not str(unique_id).startswith("model."):
                continue
            compiled = compiled_sql_of(model)
            if not compiled.strip():
                self.skipped_uncompiled += 1
                continue
            output_columns = self._output_columns(unique_id, model)
            if not output_columns:
                self.skipped_no_columns += 1
                continue
            yield unique_id, compiled, output_columns

    def _output_columns(self, unique_id: str, model: dict) -> list:
        """The model's documented columns, falling back to the catalog's list."""
        output_columns = list(model.get("columns") or {})
        if not output_columns:
            catalog_node = (self.catalog.get("nodes") or {}).get(unique_id)
            output_columns = list((catalog_node or {}).get("columns") or {})
        return output_columns

    def _relation_index(self) -> dict:
        """Map ``db.schema.table`` (and shorter forms) -> dbt unique_id."""
        index: dict = {}
        for unique_id, entity in self._all_entities():
            database, schema = db_schema(entity)
            table = entity.get("alias") or entity.get("name")
            if not table:
                continue
            full = f"{database}.{schema}.{table}".lower()
            index[full] = unique_id
            index.setdefault(f"{schema}.{table}".lower(), unique_id)
            index.setdefault(str(table).lower(), unique_id)
            relation = entity.get("relation_name")
            if relation:
                index.setdefault(str(relation).replace('"', "").lower(), unique_id)
        return index

    def _schema_from_catalog(self) -> dict:
        """Build sqlglot's nested ``{db: {schema: {table: {col: type}}}}`` schema."""
        schema: dict = {}
        for _, entity, columns in self._catalog_entities():
            database, schema_name = db_schema(entity)
            table = entity.get("alias") or entity.get("name")
            if not table:
                continue
            col_types = {
                name: (col.get("type") or "UNKNOWN")
                for name, col in (columns or {}).items()
            }
            schema.setdefault(database, {}).setdefault(schema_name, {})[table] = col_types
        return schema

    def _all_entities(self) -> Iterator[tuple[str, dict]]:
        yield from (self.manifest.get("nodes") or {}).items()
        yield from (self.manifest.get("sources") or {}).items()

    def _catalog_entities(self) -> Iterator[tuple[str, dict, dict]]:
        """Yield ``(unique_id, manifest_entity, catalog_columns)`` for schema build.

        Pairs the catalog's column list (types) with the manifest entity (the
        authoritative database/schema).
        """
        manifest_nodes = self.manifest.get("nodes") or {}
        manifest_sources = self.manifest.get("sources") or {}
        for unique_id, catalog_node in (self.catalog.get("nodes") or {}).items():
            entity = manifest_nodes.get(unique_id)
            if entity is not None:
                yield unique_id, entity, catalog_node.get("columns") or {}
        for unique_id, catalog_source in (self.catalog.get("sources") or {}).items():
            entity = manifest_sources.get(unique_id)
            if entity is not None:
                yield unique_id, entity, catalog_source.get("columns") or {}
