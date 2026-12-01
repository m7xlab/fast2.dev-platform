"""Build a per-node, per-column test-definition index from the manifest.

Forked from ``dbdocs.extract.tests_index`` (MIT, datnguye/dbt-docs), adapted to
plain manifest dicts. ``build_column_tests_index`` scans every ``test.*`` node
that has both an ``attached_node`` and a ``column_name`` and groups the test
types by the column they cover.

Column keys are stored **lowercase** so lookups are case-insensitive — Snowflake
upper-cases catalog column names while the manifest keeps the modeled casing.
Test-type lists are de-duplicated and sorted for deterministic output.
"""

from __future__ import annotations

from typing import Any


def manifest_test_node_metadata(node: dict) -> "tuple[str, str, str]":
    """Extract ``(test_type, attached_node, column_name)`` from a manifest test node.

    Returns empty strings for any field that is absent or blank. ``test_type``
    comes from ``test_metadata.name``; the other two are direct node fields.
    """
    metadata = node.get("test_metadata") or {}
    test_type = str(metadata.get("name") or "")
    attached = str(node.get("attached_node") or "")
    column = str(node.get("column_name") or "")
    return test_type, attached, column


#: Test-metadata kwargs that already appear in their own columns or are noise
#: on the per-model Tests table (model/column duplicated; severity/where rarely
#: useful per-row).
_KWARGS_HIDE = {"model", "column_name", "severity", "where", "limit", "warn_if", "error_if"}


def manifest_test_node_details(node: dict) -> "tuple[str, dict]":
    """Extract ``(description, kwargs)`` for surfacing on the per-model Tests table.

    ``kwargs`` is a filtered copy of ``test_metadata.kwargs`` minus the noise
    keys already shown elsewhere (the tested model/column). Values are kept as
    JSON-native types so the renderer can display them as code chips.
    """
    description = str(node.get("description") or "")
    metadata = node.get("test_metadata") or {}
    raw_kwargs = metadata.get("kwargs")
    kwargs: dict = {}
    if isinstance(raw_kwargs, dict):
        for key, value in raw_kwargs.items():
            if key in _KWARGS_HIDE:
                continue
            kwargs[str(key)] = (
                value if isinstance(value, (str, int, float, bool, list)) else str(value)
            )
    return description, kwargs


def build_column_tests_index(manifest: dict[str, Any]) -> dict:
    """Return ``{attached_node_id: {column_lower: [test_type, ...]}}`` from the manifest.

    Only ``test.*`` nodes that have **both** ``attached_node`` and ``column_name``
    are included — table-level tests (no column) are out of scope for per-column
    badges.
    """
    index: dict = {}
    for unique_id, node in (manifest.get("nodes") or {}).items():
        if not str(unique_id).startswith("test."):
            continue
        test_type, attached, column_name = manifest_test_node_metadata(node)
        if not test_type or not attached or not column_name:
            continue
        column_lower = column_name.lower()
        node_index = index.setdefault(attached, {})
        types = node_index.setdefault(column_lower, set())
        types.add(test_type)

    return {
        node_id: {col: sorted(types) for col, types in columns.items()}
        for node_id, columns in index.items()
    }
