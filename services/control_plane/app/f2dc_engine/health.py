"""Health Check extractor — the six dbt-project-evaluator dimensions.

Ported from ``dbdocs.extract.health`` (MIT, datnguye/dbt-docs) to plain
manifest/run_results dicts — no dbterd, no artifact-parser. Two data sources
feed it:

* The **manifest** drives the rule engine (all six DPE dimensions — testing,
  modeling, documentation, structure, performance, governance — as
  manifest-derived findings).
* An optional **``run_results.json``** adds per-test pass/fail detail to the
  testing dimension (every ``test.*`` / ``unit_test.*`` result categorized by
  test type).

If ``run_results.json`` is absent, the test pass/fail detail is skipped and a
``note`` records the path it looked for — the manifest-derived dimensions
(including test *coverage*) still render. Fail-soft throughout: a
missing/malformed artifact never sinks ``generate``.

Output shape (the ``health`` section of the data dict)::

    {enabled: true,
     dimensions: {<dim>: {issues, checked, findings: [{rule, node, node_type,
                                                      message, docs_url}]}},
     testResults: {summary, categories} | null,
     note: ""}
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Optional

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import build_scope

logger = logging.getLogger("f2dc_engine.health")

# ---------------------------------------------------------------------------
# Rule docs + shared constants
# ---------------------------------------------------------------------------

_RULES_BASE = "https://dbt-labs.github.io/dbt-project-evaluator/latest/rules"
_TESTS_DOCS = "https://docs.getdbt.com/docs/build/data-tests"
_UNIT_TESTS_DOCS = "https://docs.getdbt.com/docs/build/unit-tests"

_RULE_ANCHORS = {
    "too_many_joins": "models-with-too-many-joins",
    "staging_dependent_on_marts_or_intermediate": "staging-models-dependent-on-downstream-models",
    "staging_dependent_on_staging": "staging-models-dependent-on-other-staging-models",
}

DEFAULT_THRESHOLDS = {
    "model_fanout": 3,
    "too_many_joins": 7,
    "chained_view_dependencies": 4,
    "documentation_coverage": 100,
}

NON_PHYSICAL = {"view", "ephemeral"}

LAYER_PREFIXES = {
    "staging": ("stg_",),
    "intermediate": ("int_",),
    "marts": (),
}

SOURCE_DIRECTORIES = ("staging", "sources")


def docs_url(category: str, rule: str) -> str:
    anchor = _RULE_ANCHORS.get(rule, rule.replace("_", "-"))
    return f"{_RULES_BASE}/{category}/#{anchor}"


def finding(rule: str, category: str, node: str, node_type: str, message: str) -> dict:
    """Build a health finding dict (the unit every rule returns)."""
    return {
        "rule": rule,
        "node": node,
        "node_type": node_type,
        "message": message,
        "docs_url": docs_url(category, rule),
    }


# ---------------------------------------------------------------------------
# ManifestGraph — adjacency + node metadata over plain manifest dicts
# ---------------------------------------------------------------------------


class ManifestGraph:
    """Adjacency + node metadata over a raw dbt manifest dict, for the health rules."""

    def __init__(self, manifest: "dict | None", thresholds: "dict | None" = None) -> None:
        m = manifest or {}
        self._nodes: dict = m.get("nodes") or {}
        self._sources: dict = m.get("sources") or {}
        self._exposures: dict = m.get("exposures") or {}

        self.models = [
            dict(n, unique_id=uid)
            for uid, n in self._nodes.items()
            if str(uid).startswith("model.") and isinstance(n, dict)
        ]
        self.sources = [
            dict(n, unique_id=uid) for uid, n in self._sources.items() if isinstance(n, dict)
        ]
        self.exposures = [
            dict(n, unique_id=uid) for uid, n in self._exposures.items() if isinstance(n, dict)
        ]
        # Singular tests are custom-SQL test nodes (no test_metadata).
        self.singular_tests = [
            dict(n, unique_id=uid)
            for uid, n in self._nodes.items()
            if str(uid).startswith("test.")
            and isinstance(n, dict)
            and n.get("test_metadata") is None
        ]

        self._thresholds = {**DEFAULT_THRESHOLDS, **(thresholds or {})}

        self._parents: dict[str, list[str]] = {}
        self._children: dict[str, list[str]] = {}
        self._build_adjacency()

        self._tests_by_model: dict[str, set] = {}
        self._index_tests()

        self._chain_cache: dict[str, int] = {}

    def threshold(self, name: str) -> "int | float":
        return self._thresholds[name]

    def _build_adjacency(self) -> None:
        everything = [
            dict(n, unique_id=n.get("unique_id") or uid)
            for uid, n in self._nodes.items()
            if isinstance(n, dict)
        ] + self.exposures
        for node in everything:
            uid = str(node.get("unique_id") or "")
            if not uid:
                continue
            parents = list((node.get("depends_on") or {}).get("nodes") or [])
            self._parents[uid] = parents
            for parent in parents:
                self._children.setdefault(parent, []).append(uid)

    def _index_tests(self) -> None:
        for uid, node in self._nodes.items():
            if not str(uid).startswith("test.") or not isinstance(node, dict):
                continue
            attached = str(node.get("attached_node") or "")
            if not attached:
                continue
            metadata = node.get("test_metadata")
            test_type = str((metadata or {}).get("name") or "") if metadata else "singular"
            self._tests_by_model.setdefault(attached, set()).add(test_type)

    def tests_for(self, unique_id: str) -> set:
        return self._tests_by_model.get(unique_id, set())

    # -- adjacency -----------------------------------------------------------

    def parents(self, unique_id: str) -> "list[str]":
        return self._parents.get(unique_id, [])

    def children(self, unique_id: str) -> "list[str]":
        return self._children.get(unique_id, [])

    def node(self, unique_id: str) -> "dict | None":
        found = self._nodes.get(unique_id) or self._sources.get(unique_id)
        if not isinstance(found, dict):
            return None
        return dict(found, unique_id=found.get("unique_id") or unique_id)

    # -- node metadata -------------------------------------------------------

    @staticmethod
    def layer(model: dict) -> str:
        """staging/intermediate/marts/other, from the folder segments of ``fqn``."""
        fqn = [str(p).lower() for p in (model.get("fqn") or [])]
        for layer in ("staging", "intermediate", "marts"):
            if layer in fqn:
                return layer
        if "stg" in fqn:
            return "staging"
        if "int" in fqn:
            return "intermediate"
        if "mart" in fqn or "marts" in fqn:
            return "marts"
        return "other"

    @staticmethod
    def materialization(node: dict) -> str:
        config = node.get("config") or {}
        return str(config.get("materialized") or node.get("materialized") or "").lower()

    @staticmethod
    def access(model: dict) -> str:
        config = model.get("config") or {}
        access = config.get("access") or model.get("access")
        return str(access or "protected").lower()

    @staticmethod
    def has_source_freshness(source: dict) -> bool:
        """A ``loaded_at_field`` plus a ``warn_after``/``error_after`` count."""
        config = source.get("config") or {}
        loaded_at = source.get("loaded_at_field") or config.get("loaded_at_field")
        if not str(loaded_at or "").strip():
            return False
        freshness = source.get("freshness") or config.get("freshness")
        if not isinstance(freshness, dict):
            return False
        for bound in ("warn_after", "error_after"):
            period = freshness.get(bound)
            if isinstance(period, dict) and period.get("count") is not None:
                return True
        return False

    @staticmethod
    def contract_enforced(node: dict) -> bool:
        return bool((node.get("contract") or {}).get("enforced"))

    @staticmethod
    def raw_code(node: dict) -> str:
        return str(node.get("raw_code") or node.get("raw_sql") or "")

    def non_physical_chain_depth(self, unique_id: str) -> int:
        """Longest run of consecutive view/ephemeral models ending at (and counting) *unique_id*."""
        cache = self._chain_cache
        if unique_id in cache:
            return cache[unique_id]
        stack = [unique_id]
        on_stack = {unique_id}
        while stack:
            uid = stack[-1]
            node = self._nodes.get(uid)
            if not isinstance(node, dict) or self.materialization(node) not in NON_PHYSICAL:
                cache[uid] = 0
                stack.pop()
                on_stack.discard(uid)
                continue
            best = 0
            pending = None
            for parent in self.parents(uid):
                if parent in cache:
                    best = max(best, cache[parent])
                elif parent not in on_stack:
                    pending = parent
                    break
            if pending is not None:
                stack.append(pending)
                on_stack.add(pending)
                continue
            cache[uid] = 1 + best
            stack.pop()
            on_stack.discard(uid)
        return cache[unique_id]


def _description(node: dict) -> str:
    return str(node.get("description") or "").strip()


# ---------------------------------------------------------------------------
# Rules — testing
# ---------------------------------------------------------------------------


def test_coverage(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if not graph.tests_for(model["unique_id"]):
            out.append(
                finding(
                    "test_coverage",
                    "testing",
                    model["unique_id"],
                    "model",
                    "Model has no data tests.",
                )
            )
    return out


_PK_TEST_TYPES = {"unique", "not_null", "unique_combination_of_columns"}


def missing_primary_key_tests(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if not (_PK_TEST_TYPES & graph.tests_for(model["unique_id"])):
            out.append(
                finding(
                    "missing_primary_key_tests",
                    "testing",
                    model["unique_id"],
                    "model",
                    "No unique/not_null test — primary key is not enforced.",
                )
            )
    return out


def missing_source_freshness(graph: ManifestGraph) -> "list[dict]":
    out = []
    for src in graph.sources:
        if not graph.has_source_freshness(src):
            name = str(src.get("source_name") or "") or src["unique_id"]
            table = str(src.get("name") or "")
            out.append(
                finding(
                    "missing_source_freshness",
                    "testing",
                    src["unique_id"],
                    "source",
                    f"Source '{name}.{table}' has no freshness check configured.",
                )
            )
    return out


# ---------------------------------------------------------------------------
# Rules — documentation
# ---------------------------------------------------------------------------


def undocumented_models(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if not _description(model):
            out.append(
                finding(
                    "undocumented_models",
                    "documentation",
                    model["unique_id"],
                    "model",
                    "No model-level description.",
                )
            )
    return out


def undocumented_sources(graph: ManifestGraph) -> "list[dict]":
    out = []
    seen: set = set()
    for src in graph.sources:
        source_name = str(src.get("source_name") or "")
        if source_name in seen:
            continue
        if not str(src.get("source_description") or "").strip():
            seen.add(source_name)
            out.append(
                finding(
                    "undocumented_sources",
                    "documentation",
                    "source." + source_name if source_name else src["unique_id"],
                    "source",
                    f"Source '{source_name or src['unique_id']}' has no description.",
                )
            )
    return out


def documentation_coverage(graph: ManifestGraph) -> "list[dict]":
    models = graph.models
    if not models:
        return []
    documented = sum(1 for m in models if _description(m))
    coverage = round(documented * 100 / len(models), 1)
    if coverage >= graph.threshold("documentation_coverage"):
        return []
    return [
        finding(
            "documentation_coverage",
            "documentation",
            "project",
            "project",
            f"Only {coverage}% of models are documented "
            f"({documented}/{len(models)}) — below the configured target.",
        )
    ]


def undocumented_source_tables(graph: ManifestGraph) -> "list[dict]":
    out = []
    for src in graph.sources:
        if not _description(src):
            out.append(
                finding(
                    "undocumented_source_tables",
                    "documentation",
                    src["unique_id"],
                    "source",
                    "Source table has no description.",
                )
            )
    return out


# ---------------------------------------------------------------------------
# Rules — modeling
# ---------------------------------------------------------------------------

_REF_SENTINEL_PREFIX = "__dbt_ref_"
_REF_OR_SOURCE = re.compile(r"{{[-\s]*(?:ref|source)\s*\(.*?\)[-\s]*}}", re.IGNORECASE | re.DOTALL)
_OTHER_JINJA = re.compile(r"{[{%].*?[%}]}", re.DOTALL)


def direct_join_to_source(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        parents = graph.parents(model["unique_id"])
        has_model = any(p.startswith("model.") for p in parents)
        has_source = any(p.startswith("source.") for p in parents)
        if has_model and has_source:
            out.append(
                finding(
                    "direct_join_to_source",
                    "modeling",
                    model["unique_id"],
                    "model",
                    "References a model and a source in the same query — add a staging model.",
                )
            )
    return out


def duplicate_sources(graph: ManifestGraph) -> "list[dict]":
    by_relation: dict = {}
    for src in graph.sources:
        key = (
            str(src.get("database") or "").lower(),
            str(src.get("schema") or "").lower(),
            str(src.get("identifier") or src.get("name") or "").lower(),
        )
        by_relation.setdefault(key, []).append(src["unique_id"])
    out = []
    for ids in by_relation.values():
        if len(ids) > 1:
            for uid in ids:
                out.append(
                    finding(
                        "duplicate_sources",
                        "modeling",
                        uid,
                        "source",
                        "Multiple source definitions point at the same database location.",
                    )
                )
    return out


def model_fanout(graph: ManifestGraph) -> "list[dict]":
    limit = graph.threshold("model_fanout")
    out = []
    for model in graph.models:
        kids = [c for c in graph.children(model["unique_id"]) if c.startswith("model.")]
        if len(kids) > limit:
            out.append(
                finding(
                    "model_fanout",
                    "modeling",
                    model["unique_id"],
                    "model",
                    f"{len(kids)} direct model children (> {limit}) — "
                    "consider pushing logic into BI or consolidating.",
                )
            )
    return out


def multiple_sources_joined(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        src_parents = [p for p in graph.parents(model["unique_id"]) if p.startswith("source.")]
        if len(src_parents) > 1:
            out.append(
                finding(
                    "multiple_sources_joined",
                    "modeling",
                    model["unique_id"],
                    "model",
                    f"Joins {len(src_parents)} sources — split into one staging model per source.",
                )
            )
    return out


def rejoining_of_upstream_concepts(graph: ManifestGraph) -> "list[dict]":
    out = []
    for b in graph.models:
        b_children = [c for c in graph.children(b["unique_id"]) if c.startswith("model.")]
        if len(b_children) != 1:
            continue
        b_parents = set(graph.parents(b["unique_id"]))
        c_parents = set(graph.parents(b_children[0]))
        if b_parents & c_parents:
            out.append(
                finding(
                    "rejoining_of_upstream_concepts",
                    "modeling",
                    b["unique_id"],
                    "model",
                    "Its only child also depends on a shared upstream — a redundant DAG loop.",
                )
            )
    return out


def downstream_models_dependent_on_source(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if graph.layer(model) == "staging":
            continue
        if any(p.startswith("source.") for p in graph.parents(model["unique_id"])):
            out.append(
                finding(
                    "downstream_models_dependent_on_source",
                    "modeling",
                    model["unique_id"],
                    "model",
                    "A non-staging model selects from a source — route it through a staging model.",
                )
            )
    return out


def _number_refs(raw_code: str) -> str:
    out = []
    last = 0
    for index, match in enumerate(_REF_OR_SOURCE.finditer(raw_code)):
        out.append(raw_code[last : match.start()])
        out.append(f"{_REF_SENTINEL_PREFIX}{index}__")
        last = match.end()
    out.append(raw_code[last:])
    return "".join(out)


def _hard_coded_relations(raw_code: str) -> "list[str]":
    """Real tables the raw SQL selects from outside ref()/source() (CTEs excluded)."""
    sql = _OTHER_JINJA.sub(" ", _number_refs(raw_code))
    if not sql.strip():
        return []
    try:
        root = build_scope(sqlglot.parse_one(sql))
        if root is None:
            return []
        return [
            source.sql()
            for scope in root.traverse()
            for _alias, (_node, source) in scope.selected_sources.items()
            if isinstance(source, exp.Table) and not source.name.startswith(_REF_SENTINEL_PREFIX)
        ]
    except SqlglotError:
        return []


def hard_coded_references(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        relations = _hard_coded_relations(graph.raw_code(model))
        if relations:
            shown = ", ".join(sorted(set(relations)))
            out.append(
                finding(
                    "hard_coded_references",
                    "modeling",
                    model["unique_id"],
                    "model",
                    f"Hard-coded relation(s) {shown} — replace with ref()/source().",
                )
            )
    return out


def root_models(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if not graph.parents(model["unique_id"]):
            out.append(
                finding(
                    "root_models",
                    "modeling",
                    model["unique_id"],
                    "model",
                    "No refs or sources — cannot be traced to a declared origin.",
                )
            )
    return out


def source_fanout(graph: ManifestGraph) -> "list[dict]":
    out = []
    for src in graph.sources:
        kids = [c for c in graph.children(src["unique_id"]) if c.startswith("model.")]
        if len(kids) > 1:
            out.append(
                finding(
                    "source_fanout",
                    "modeling",
                    src["unique_id"],
                    "source",
                    f"Referenced by {len(kids)} models — route all but one through staging.",
                )
            )
    return out


def _staging_parent_layers(graph: ManifestGraph, model: dict, layers: tuple) -> bool:
    for parent in graph.parents(model["unique_id"]):
        if not parent.startswith("model."):
            continue
        pnode = graph.node(parent)
        if pnode is not None and graph.layer(pnode) in layers:
            return True
    return False


def staging_dependent_on_staging(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if graph.layer(model) != "staging":
            continue
        if _staging_parent_layers(graph, model, ("staging",)):
            out.append(
                finding(
                    "staging_dependent_on_staging",
                    "modeling",
                    model["unique_id"],
                    "model",
                    "A staging model depends on another staging model.",
                )
            )
    return out


def staging_dependent_on_marts_or_intermediate(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if graph.layer(model) != "staging":
            continue
        if _staging_parent_layers(graph, model, ("intermediate", "marts")):
            out.append(
                finding(
                    "staging_dependent_on_marts_or_intermediate",
                    "modeling",
                    model["unique_id"],
                    "model",
                    "A staging model depends on an intermediate/marts model.",
                )
            )
    return out


def unused_sources(graph: ManifestGraph) -> "list[dict]":
    out = []
    for src in graph.sources:
        if all(c.startswith("test.") for c in graph.children(src["unique_id"])):
            out.append(
                finding(
                    "unused_sources",
                    "modeling",
                    src["unique_id"],
                    "source",
                    "Declared but never referenced — remove the unused source.",
                )
            )
    return out


def too_many_joins(graph: ManifestGraph) -> "list[dict]":
    limit = graph.threshold("too_many_joins")
    out = []
    for model in graph.models:
        parents = graph.parents(model["unique_id"])
        if len(parents) >= limit:
            out.append(
                finding(
                    "too_many_joins",
                    "modeling",
                    model["unique_id"],
                    "model",
                    f"{len(parents)} upstream dependencies (≥ {limit}) — "
                    "split into intermediate models.",
                )
            )
    return out


# ---------------------------------------------------------------------------
# Rules — structure
# ---------------------------------------------------------------------------


def model_naming_conventions(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        layer = graph.layer(model)
        prefixes = LAYER_PREFIXES.get(layer)
        if not prefixes:
            continue
        name = str(model.get("name") or "")
        if not name.startswith(prefixes):
            expected = "/".join(prefixes)
            out.append(
                finding(
                    "model_naming_conventions",
                    "structure",
                    model["unique_id"],
                    "model",
                    f"{layer} model '{name}' should be prefixed {expected}.",
                )
            )
    return out


def model_directories(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        layer = graph.layer(model)
        if layer == "other":
            continue
        path = str(model.get("path") or "")
        if layer not in path.split("/"):
            out.append(
                finding(
                    "model_directories",
                    "structure",
                    model["unique_id"],
                    "model",
                    f"{layer} model is not under a '{layer}/' directory.",
                )
            )
    return out


def test_directories(graph: ManifestGraph) -> "list[dict]":
    out = []
    for test in graph.singular_tests:
        path = str(test.get("original_file_path") or test.get("path") or "")
        if "tests" not in path.split("/"):
            out.append(
                finding(
                    "test_directories",
                    "structure",
                    test["unique_id"],
                    "test",
                    "Singular test is not under a 'tests/' directory.",
                )
            )
    return out


def source_directories(graph: ManifestGraph) -> "list[dict]":
    out = []
    seen: set = set()
    for src in graph.sources:
        path = str(src.get("path") or "")
        if path in seen:
            continue
        seen.add(path)
        if not set(path.split("/")) & set(SOURCE_DIRECTORIES):
            out.append(
                finding(
                    "source_directories",
                    "structure",
                    src["unique_id"],
                    "source",
                    "Source definition is not under a 'staging/' or 'sources/' directory.",
                )
            )
    return out


# ---------------------------------------------------------------------------
# Rules — performance
# ---------------------------------------------------------------------------


def chained_view_dependencies(graph: ManifestGraph) -> "list[dict]":
    limit = graph.threshold("chained_view_dependencies")
    out = []
    for model in graph.models:
        if graph.materialization(model) not in NON_PHYSICAL:
            continue
        depth = graph.non_physical_chain_depth(model["unique_id"])
        if depth >= limit:
            out.append(
                finding(
                    "chained_view_dependencies",
                    "performance",
                    model["unique_id"],
                    "model",
                    f"At the end of a {depth}-deep view/ephemeral chain — materialize as a table.",
                )
            )
    return out


def exposure_parents_materializations(graph: ManifestGraph) -> "list[dict]":
    out = []
    for exposure in graph.exposures:
        for parent in graph.parents(exposure["unique_id"]):
            if parent.startswith("source."):
                out.append(
                    finding(
                        "exposure_parents_materializations",
                        "performance",
                        exposure["unique_id"],
                        "exposure",
                        "Exposure depends directly on a source — route through a model.",
                    )
                )
                break
            pnode = graph.node(parent)
            if pnode is not None and graph.materialization(pnode) not in ("table", "incremental"):
                out.append(
                    finding(
                        "exposure_parents_materializations",
                        "performance",
                        exposure["unique_id"],
                        "exposure",
                        "Exposure depends on a non-table/incremental model.",
                    )
                )
                break
    return out


# ---------------------------------------------------------------------------
# Rules — governance
# ---------------------------------------------------------------------------


def public_models_without_contracts(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if graph.access(model) == "public" and not graph.contract_enforced(model):
            out.append(
                finding(
                    "public_models_without_contracts",
                    "governance",
                    model["unique_id"],
                    "model",
                    "Public model has no enforced contract.",
                )
            )
    return out


def undocumented_public_models(graph: ManifestGraph) -> "list[dict]":
    out = []
    for model in graph.models:
        if graph.access(model) == "public" and not _description(model):
            out.append(
                finding(
                    "undocumented_public_models",
                    "governance",
                    model["unique_id"],
                    "model",
                    "Public model has no description.",
                )
            )
    return out


def exposures_dependent_on_private_models(graph: ManifestGraph) -> "list[dict]":
    out = []
    for exposure in graph.exposures:
        for parent in graph.parents(exposure["unique_id"]):
            pnode = graph.node(parent)
            is_private_model = (
                pnode is not None
                and str(parent).startswith("model.")
                and graph.access(pnode) != "public"
            )
            if is_private_model:
                out.append(
                    finding(
                        "exposures_dependent_on_private_models",
                        "governance",
                        exposure["unique_id"],
                        "exposure",
                        "Exposure depends on a non-public model.",
                    )
                )
                break
    return out


# ---------------------------------------------------------------------------
# Dimension assembly
# ---------------------------------------------------------------------------

DIMENSION_RULES: "dict[str, list]" = {
    "testing": [test_coverage, missing_primary_key_tests, missing_source_freshness],
    "documentation": [
        documentation_coverage,
        undocumented_models,
        undocumented_sources,
        undocumented_source_tables,
    ],
    "modeling": [
        direct_join_to_source,
        downstream_models_dependent_on_source,
        duplicate_sources,
        hard_coded_references,
        model_fanout,
        multiple_sources_joined,
        rejoining_of_upstream_concepts,
        root_models,
        source_fanout,
        staging_dependent_on_staging,
        staging_dependent_on_marts_or_intermediate,
        unused_sources,
        too_many_joins,
    ],
    "structure": [
        model_naming_conventions,
        model_directories,
        source_directories,
        test_directories,
    ],
    "performance": [chained_view_dependencies, exposure_parents_materializations],
    "governance": [
        public_models_without_contracts,
        undocumented_public_models,
        exposures_dependent_on_private_models,
    ],
}

#: Display order (testing first) — mirrors the SPA's ``HEALTH_DIM_ORDER``.
DIMENSION_ORDER = tuple(DIMENSION_RULES.keys())

_RULE_ERRORS = (AttributeError, TypeError, ValueError, KeyError, RecursionError)


class DimensionAnalyzer:
    """Run every health rule against a manifest and group findings by dimension."""

    def __init__(self, manifest: "dict | None", config: "dict | None" = None) -> None:
        config = config or {}
        thresholds = config.get("thresholds") if isinstance(config.get("thresholds"), dict) else {}
        self._graph = ManifestGraph(manifest, thresholds=thresholds)
        self._disabled_rules = set(config.get("disable") or [])
        self._disabled_dimensions = set(config.get("disable_dimensions") or [])

    def analyze(self) -> dict:
        graph = self._graph
        model_count = len(graph.models)
        source_count = len(graph.sources)
        dimensions: dict = {}
        for dimension, rules in DIMENSION_RULES.items():
            if dimension in self._disabled_dimensions:
                continue
            findings: list = []
            for rule in rules:
                if rule.__name__ in self._disabled_rules:
                    continue
                try:
                    findings.extend(rule(graph))
                except _RULE_ERRORS as exc:
                    logger.warning(
                        "health dimension %s: rule %s failed: %s — skipping.",
                        dimension,
                        rule.__name__,
                        exc,
                    )
            dimensions[dimension] = {
                "issues": len(findings),
                "checked": self._checked(dimension, model_count, source_count),
                "findings": findings,
            }
        return dimensions

    @staticmethod
    def _checked(dimension: str, model_count: int, source_count: int) -> int:
        if dimension in ("modeling", "documentation", "structure"):
            return model_count + source_count
        return model_count



# ---------------------------------------------------------------------------
# run_results.json — per-test pass/fail detail
# ---------------------------------------------------------------------------

# fmt: off
TEST_CATEGORIES: dict[str, str] = {
    "not_null": "integrity",
    "unique": "integrity",
    "unique_combination_of_columns": "integrity",
    "not_null_proportion": "integrity",
    "not_constant": "integrity",
    "relationships": "referential",
    "relationships_where": "referential",
    "relationships_test": "referential",
    "accepted_values": "validity",
    "accepted_range": "validity",
    "not_accepted_values": "validity",
    "mutually_exclusive_ranges": "validity",
    "expression_is_true": "business_logic",
    "equal_rowcount": "business_logic",
    "fewer_rows_than": "business_logic",
    "cardinality_equality": "business_logic",
    "at_least_one": "business_logic",
    "freshness": "freshness",
    "source_freshness": "freshness",
}
# fmt: on

_CATEGORIES = ("integrity", "referential", "validity", "business_logic", "freshness")
_FALLBACK_CATEGORY = "other"
_UNIT_CATEGORY = "unit"
_ALL_CATEGORIES = _CATEGORIES + (_FALLBACK_CATEGORY, _UNIT_CATEGORY)

_DATA_TEST_PREFIX = "test."
_UNIT_TEST_PREFIX = "unit_test."
_PASS_ALIASES = {"success", "ok"}
_KNOWN_TYPES = tuple(sorted(TEST_CATEGORIES, key=len, reverse=True))


def _status_value(status: Any) -> str:
    raw = str(getattr(status, "value", status) or "unknown").lower()
    return "pass" if raw in _PASS_ALIASES else raw


def _short_name(unique_id: str) -> str:
    return str(unique_id).rsplit(".", 1)[-1] if unique_id else ""


def _infer_test_type(unique_id: str) -> str:
    parts = str(unique_id).split(".")
    name = (parts[2] if len(parts) >= 3 else unique_id).lower()
    for test_type in _KNOWN_TYPES:
        if name.startswith(test_type + "_") or name == test_type:
            return test_type
    return ""


class HealthCheckExtractor:
    """Build the ``health`` section of the data dict from manifest + run_results."""

    def __init__(
        self,
        run_results_path: "str | Path",
        manifest: "dict | None" = None,
        config: "dict | None" = None,
    ) -> None:
        self._path = Path(run_results_path)
        self._manifest = manifest or {}
        self._config = config or {}
        self._nodes = self._manifest.get("nodes") or {}
        self._unit_tests = self._manifest.get("unit_tests") or {}

    def extract(self) -> dict:
        """Build the ``health`` section. Fail-soft throughout."""
        dimensions = DimensionAnalyzer(self._manifest, config=self._config).analyze()
        health: dict = {"enabled": True, "dimensions": dimensions}

        results = self._load_results()
        if results is None:
            health["testResults"] = None
            health["note"] = f"run_results.json not found at {self._path} — test results skipped."
            return health

        health["testResults"] = self._build_test_results(results)
        return health

    # -- run_results parsing -------------------------------------------------

    def _load_results(self) -> "list | None":
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            logger.warning("health check: run_results.json not found at %s — skipping.", self._path)
            return None
        except OSError as exc:
            logger.warning("health check: could not read %s: %s — skipping.", self._path, exc)
            return None
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("health check: could not parse %s: %s — skipping.", self._path, exc)
            return None
        results = raw.get("results") if isinstance(raw, dict) else None
        if not isinstance(results, list):
            logger.warning("health check: %s has no results list — skipping.", self._path)
            return None
        return results

    def _build_test_results(self, results: list) -> dict:
        findings = [self._to_finding(r) for r in results if self._is_test_result(r)]
        categories: dict[str, list] = {cat: [] for cat in _ALL_CATEGORIES}
        for finding_ in findings:
            categories.setdefault(finding_["category"], []).append(
                {k: v for k, v in finding_.items() if k != "category"}
            )
        return {"summary": self._summary(findings), "categories": categories}

    def _is_test_result(self, result: Any) -> bool:
        uid = str((result or {}).get("unique_id") or "")
        if not (
            uid.startswith(_DATA_TEST_PREFIX) or uid.startswith(_UNIT_TEST_PREFIX)
        ):
            return False
        # The manifest is scoped to the project's own content at load time
        # (package tests excluded) — a result whose test node is no longer in
        # it is package content and is not counted as analyzed here either.
        return uid in self._nodes or uid in self._unit_tests

    def _to_finding(self, result: dict) -> dict:
        result = result or {}
        uid = str(result.get("unique_id") or "")
        is_unit = uid.startswith(_UNIT_TEST_PREFIX)
        if is_unit:
            test_type, model, column, category = (
                "unit_test",
                self._unit_test_model(uid),
                "",
                _UNIT_CATEGORY,
            )
            description, kwargs = "", {}
        else:
            node = self._nodes.get(uid)
            test_type, model, column = self._resolve_metadata(node, uid)
            category = TEST_CATEGORIES.get(test_type, _FALLBACK_CATEGORY)
            description, kwargs = self._resolve_details(node)
        return {
            "rule": _short_name(uid),
            "kind": "unit" if is_unit else "data",
            "test_type": test_type or "custom",
            "model": model,
            "column": column,
            "status": _status_value(result.get("status")),
            "failures": int(result.get("failures") or 0),
            "message": str(result.get("message") or ""),
            "description": description,
            "kwargs": kwargs,
            "category": category,
            "docs_url": _UNIT_TESTS_DOCS if is_unit else _TESTS_DOCS,
        }

    def _resolve_metadata(self, node: "dict | None", unique_id: str) -> "tuple[str, str, str]":
        if isinstance(node, dict):
            metadata = node.get("test_metadata") or {}
            test_type = str(metadata.get("name") or "")
            attached = str(node.get("attached_node") or "")
            column = str(node.get("column_name") or "")
            return test_type, _short_name(attached), column
        return _infer_test_type(unique_id), "", ""

    def _resolve_details(self, node: "dict | None") -> "tuple[str, dict]":
        if not isinstance(node, dict):
            return "", {}
        description = str(node.get("description") or "")
        metadata = node.get("test_metadata") or {}
        raw_kwargs = metadata.get("kwargs")
        kwargs: dict = {}
        if isinstance(raw_kwargs, dict):
            hide = {"model", "column_name", "severity", "where", "limit", "warn_if", "error_if"}
            for key, value in raw_kwargs.items():
                if key in hide:
                    continue
                kwargs[str(key)] = (
                    value if isinstance(value, (str, int, float, bool, list)) else str(value)
                )
        return description, kwargs

    def _unit_test_model(self, unique_id: str) -> str:
        node = self._unit_tests.get(unique_id)
        if isinstance(node, dict):
            model = str(node.get("model") or "")
            if model:
                return model
        parts = str(unique_id).split(".")
        return parts[2] if len(parts) >= 4 else ""

    @staticmethod
    def _summary(findings: list) -> dict:
        summary = {"pass": 0, "warn": 0, "fail": 0, "error": 0, "skipped": 0, "total": 0}
        for f in findings:
            status = f.get("status", "unknown")
            if status in summary:
                summary[status] += 1
            summary["total"] += 1
        return summary
