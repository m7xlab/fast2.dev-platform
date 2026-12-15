"""JSON Schema literals for the static ``api/v1/`` REST surface.

Ported from ``dbdocs.site.api_schema`` (MIT, datnguye/dbt-docs). Each constant
describes the shape of one doc type emitted by ``generate._write_api``. They
are hand-authored (not generated from runtime data) and written verbatim as
``api/v1/schema/*.json``; every emitted doc carries a relative ``$schema``
self-pointer.

Keep schema definitions loose on extension points (``additionalProperties:
true``) so per-resource-type sub-dicts and future fields never break
validation — the schema documents the *stable* contract, not every optional
key.
"""

from __future__ import annotations

_DRAFT = "https://json-schema.org/draft/2020-12/schema"

INDEX_SCHEMA: dict = {
    "$schema": _DRAFT,
    "$id": "index.schema.json",
    "title": "f2dc api/v1/index.json",
    "description": "Entry-point index for the f2dc static REST API. Lists every node "
    "stub and surface-level metadata for a generated catalog.",
    "type": "object",
    "required": ["$schema", "metadata", "counts", "generated_at", "nodes"],
    "additionalProperties": True,
    "properties": {
        "$schema": {"type": "string"},
        "metadata": {"type": "object", "additionalProperties": True},
        "counts": {"type": "object", "additionalProperties": {"type": "integer"}},
        "generated_at": {"type": "string"},
        "nodes": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "resource_type", "node_url"],
                "additionalProperties": True,
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "label": {"type": "string"},
                    "resource_type": {"type": "string"},
                    "database": {"type": "string"},
                    "schema": {"type": "string"},
                    "description": {"type": "string"},
                    "node_url": {"type": "string"},
                },
            },
        },
    },
}

NODE_SCHEMA: dict = {
    "$schema": _DRAFT,
    "$id": "node.schema.json",
    "title": "f2dc api/v1/nodes/<id>.json",
    "description": "One node record, self-contained: display fields plus depends_on, "
    "referenced_by and column-level lineage.",
    "type": "object",
    "required": ["$schema", "id", "resource_type"],
    "additionalProperties": True,
    "properties": {
        "$schema": {"type": "string"},
        "id": {"type": "string"},
        "name": {"type": "string"},
        "label": {"type": "string"},
        "resource_type": {"type": "string"},
        "database": {"type": "string"},
        "schema": {"type": "string"},
        "package": {"type": "string"},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "relation_name": {"type": "string"},
        "columns": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        "raw_code": {"type": "string"},
        "compiled_code": {"type": "string"},
        "depends_on": {"type": "array", "items": {"type": "string"}},
        "referenced_by": {"type": "array", "items": {"type": "string"}},
        "columnLineage": {"type": "object", "additionalProperties": True},
        "column_referenced_by": {"type": "object", "additionalProperties": True},
    },
}

LINEAGE_SCHEMA: dict = {
    "$schema": _DRAFT,
    "$id": "lineage.schema.json",
    "title": "f2dc api/v1/lineage.json",
    "description": "The full node-level lineage graph.",
    "type": "object",
    "required": ["$schema", "edges", "parents", "children"],
    "additionalProperties": True,
    "properties": {
        "$schema": {"type": "string"},
        "edges": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["source", "target"],
                "properties": {"source": {"type": "string"}, "target": {"type": "string"}},
            },
        },
        "parents": {"type": "object", "additionalProperties": {"type": "array"}},
        "children": {"type": "object", "additionalProperties": {"type": "array"}},
    },
}

HEALTH_SCHEMA: dict = {
    "$schema": _DRAFT,
    "$id": "health.schema.json",
    "title": "f2dc api/v1/health.json",
    "description": "The Health Check section: six DPE dimensions + per-test results.",
    "type": "object",
    "required": ["$schema", "enabled", "dimensions"],
    "additionalProperties": True,
    "properties": {
        "$schema": {"type": "string"},
        "enabled": {"type": "boolean"},
        "dimensions": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "properties": {
                    "issues": {"type": "integer"},
                    "checked": {"type": "integer"},
                    "findings": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
                },
            },
        },
        "testResults": {"type": ["object", "null"], "additionalProperties": True},
        "note": {"type": "string"},
    },
}

COLUMN_LINEAGE_SCHEMA: dict = {
    "$schema": _DRAFT,
    "$id": "column-lineage.schema.json",
    "title": "f2dc api/v1/column-lineage.json",
    "description": "Whole-graph column lineage: upstream edges + inverted downstream children.",
    "type": "object",
    "required": ["$schema", "skipped", "edges", "children"],
    "additionalProperties": True,
    "properties": {
        "$schema": {"type": "string"},
        "skipped": {"type": "integer"},
        "edges": {"type": "object", "additionalProperties": {"type": "array"}},
        "children": {"type": "object", "additionalProperties": {"type": "array"}},
    },
}



def _agent_schema(name: str, description: str, required: list[str]) -> dict:
    return {
        "$schema": _DRAFT,
        "$id": f"{name}.schema.json",
        "title": f"f2dc api/v1/{name}.json",
        "description": description,
        "type": "object",
        "required": ["$schema", *required],
        "additionalProperties": True,
        "properties": {"$schema": {"type": "string"}},
    }


BRIEF_SCHEMA = _agent_schema(
    "brief",
    "Project at a glance for agents: layers, key models, sources, relationships, tests, "
    "health, semantic layer, conventions and gaps. Lists are ranked and capped.",
    ["project", "layers", "key_models", "sources", "relationships", "tests", "health",
     "semantic_layer", "conventions", "gaps"],
)
TESTS_SCHEMA = _agent_schema(
    "tests", "Per-node data tests, unit tests, column coverage and last run status.", ["summary", "nodes"]
)
SEMANTIC_SCHEMA = _agent_schema(
    "semantic", "Semantic models (entities, dimensions, measures), metrics and saved queries.",
    ["summary", "semantic_models", "metrics", "saved_queries"],
)
ERD_SCHEMA = _agent_schema(
    "erd", "Declared relationships between models with columns, cardinality and declaring source.",
    ["enabled", "total", "relationships"],
)

#: filename -> schema, written under ``api/v1/schema/``.
SCHEMA_FILES: "dict[str, dict]" = {
    "index.schema.json": INDEX_SCHEMA,
    "node.schema.json": NODE_SCHEMA,
    "lineage.schema.json": LINEAGE_SCHEMA,
    "health.schema.json": HEALTH_SCHEMA,
    "column-lineage.schema.json": COLUMN_LINEAGE_SCHEMA,
    "brief.schema.json": BRIEF_SCHEMA,
    "tests.schema.json": TESTS_SCHEMA,
    "semantic.schema.json": SEMANTIC_SCHEMA,
    "erd.schema.json": ERD_SCHEMA,
}
