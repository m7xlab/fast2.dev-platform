"""Nav-tree extraction — the SPA's ``tree.byDatabase`` section.

``build_tree`` groups physical node ids (models, seeds, snapshots, sources,
analyses, operations) into an ordered ``{database: {schema: [ids]}}`` nav tree.
Typeless resources (metrics, semantic models, saved queries, unit tests,
exposures) carry empty ``database``/``schema`` and are navigated via per-type
tabs in the SPA — they are excluded here.
"""

from __future__ import annotations

from typing import Any

from .artifacts import CODE_ONLY_PREFIXES, NODE_PREFIXES

#: unique_id prefixes for resources with real database/schema coordinates that
#: belong in the catalog nav tree.
_PHYSICAL_PREFIXES = NODE_PREFIXES + CODE_ONLY_PREFIXES + ("source.",)


def build_tree(nodes: dict) -> dict:
    """Group physical node ids into an ordered ``{database: {schema: [ids]}}`` nav tree."""
    by_database: dict = {}
    for unique_id, record in nodes.items():
        if not str(unique_id).startswith(_PHYSICAL_PREFIXES):
            continue
        database = record["database"]
        schema = record["schema"]
        by_database.setdefault(database, {}).setdefault(schema, []).append(unique_id)
    return {
        database: {
            schema: sorted(by_database[database][schema], key=lambda i: nodes[i]["label"])
            for schema in sorted(by_database[database])
        }
        for database in sorted(by_database)
    }
