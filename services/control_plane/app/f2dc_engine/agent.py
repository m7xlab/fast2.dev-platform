"""Agent-oriented documents for the static ``api/v1/`` tree.

Four documents give an agent a concrete picture of one dbt project without a
human explaining it:

* ``brief.json``     — the project at a glance: layers, sources, key models,
  relationships, tests, health, semantic layer, conventions and gaps. Bounded
  in size: lists are ranked and capped, the full detail lives in the other
  documents.
* ``tests.json``     — per-model data tests, unit tests, column coverage and
  last run status.
* ``semantic.json``  — semantic models, metrics and saved queries.
* ``erd.json``       — declared relationships between models.

Everything is derived from data :func:`generate.build_data` already holds plus
the scoped manifest and ``run_results.json``. Fail-soft: a malformed section
degrades to an empty one and never sinks the build.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .health import (
    DEFAULT_THRESHOLDS,
    LAYER_PREFIXES,
    SOURCE_DIRECTORIES,
    ManifestGraph,
)

logger = logging.getLogger("f2dc_engine.agent")

LAYERS = ("staging", "intermediate", "marts", "other")
BRIEF_TOP = 15
LAYER_EXAMPLES = 8
DESCRIPTION_CHARS = 160
README_CHARS = 3000
BRIEF_MAX_CHARS = 20_000


def _short(text: Any, limit: int = DESCRIPTION_CHARS) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _status(raw: Any) -> str:
    value = str(raw or "").lower()
    return "pass" if value in ("success", "ok", "pass") else value


def load_test_status(run_results_path: Path) -> dict[str, dict]:
    """``{unique_id: {status, failures}}`` for every test result; empty when absent."""
    try:
        raw = json.loads(Path(run_results_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    results = raw.get("results") if isinstance(raw, dict) else None
    out: dict[str, dict] = {}
    for result in results or []:
        uid = str((result or {}).get("unique_id") or "")
        if uid.startswith(("test.", "unit_test.")):
            out[uid] = {"status": _status(result.get("status")), "failures": int(result.get("failures") or 0)}
    return out


# ---------------------------------------------------------------------------
# tests.json
# ---------------------------------------------------------------------------


def _unit_test_model(test: dict, model_ids: set) -> str:
    for parent in (test.get("depends_on") or {}).get("nodes") or []:
        if parent in model_ids:
            return parent
    return ""


def build_tests(manifest: dict, nodes: dict, status: dict[str, dict]) -> dict:
    """Per-model tests and column coverage."""
    targets = {
        uid: n for uid, n in nodes.items() if str(uid).startswith(("model.", "seed.", "snapshot.", "source."))
    }
    per_node: dict[str, dict] = {
        uid: {"node": uid, "name": n.get("name", ""), "resource_type": n.get("resource_type", ""),
              "data_tests": [], "unit_tests": []}
        for uid, n in targets.items()
    }

    for uid, test in (manifest.get("nodes") or {}).items():
        if not str(uid).startswith("test.") or not isinstance(test, dict):
            continue
        attached = str(test.get("attached_node") or "")
        if not attached:
            parents = [p for p in (test.get("depends_on") or {}).get("nodes") or [] if p in per_node]
            attached = parents[0] if len(parents) == 1 else ""
        if attached not in per_node:
            continue
        metadata = test.get("test_metadata") or {}
        entry = {
            "id": uid,
            "type": str(metadata.get("name") or "singular"),
            "column": str(test.get("column_name") or ""),
            "severity": str((test.get("config") or {}).get("severity") or ""),
        }
        kwargs = metadata.get("kwargs") or {}
        if entry["type"] in ("relationships", "relationships_where") and isinstance(kwargs, dict):
            entry["to"] = str(kwargs.get("to") or "")
            entry["field"] = str(kwargs.get("field") or "")
        entry.update(status.get(uid, {}))
        per_node[attached]["data_tests"].append(entry)

    model_ids = {uid for uid in per_node if uid.startswith("model.")}
    for uid, test in (manifest.get("unit_tests") or {}).items():
        model = _unit_test_model(test or {}, model_ids)
        if model:
            per_node[model]["unit_tests"].append({"id": uid, "name": (test or {}).get("name") or "", **status.get(uid, {})})

    for uid, record in per_node.items():
        columns = [c.get("name") for c in (targets[uid].get("columns") or []) if c.get("name")]
        tested = {t["column"].lower() for t in record["data_tests"] if t["column"]}
        record["columns_total"] = len(columns)
        record["columns_tested"] = sum(1 for c in columns if str(c).lower() in tested)
        record["untested_columns"] = [c for c in columns if str(c).lower() not in tested]
        types = {t["type"] for t in record["data_tests"]}
        record["has_primary_key_test"] = bool({"unique", "unique_combination_of_columns"} & types) or (
            "dbt_utils.unique_combination_of_columns" in types
        )
        record["failing"] = [
            t["id"] for t in record["data_tests"] + record["unit_tests"] if t.get("status") in ("fail", "error")
        ]

    items = sorted(per_node.values(), key=lambda r: r["node"])
    models = [r for r in items if r["resource_type"] == "model"]
    all_tests = [t for r in items for t in r["data_tests"] + r["unit_tests"]]
    summary = {
        "models": len(models),
        "models_with_tests": sum(1 for r in models if r["data_tests"] or r["unit_tests"]),
        "models_with_primary_key_test": sum(1 for r in models if r["has_primary_key_test"]),
        "columns_total": sum(r["columns_total"] for r in models),
        "columns_tested": sum(r["columns_tested"] for r in models),
        "data_tests": sum(len(r["data_tests"]) for r in items),
        "unit_tests": sum(len(r["unit_tests"]) for r in items),
        "last_run": {
            key: sum(1 for t in all_tests if t.get("status") == key) for key in ("pass", "warn", "fail", "error", "skipped")
        },
        "results_available": bool(status),
    }
    summary["model_coverage_pct"] = round(100 * summary["models_with_tests"] / summary["models"]) if models else 0
    summary["column_coverage_pct"] = (
        round(100 * summary["columns_tested"] / summary["columns_total"]) if summary["columns_total"] else 0
    )
    return {"summary": summary, "nodes": items}


# ---------------------------------------------------------------------------
# semantic.json
# ---------------------------------------------------------------------------


def _names(items: Any, keys: tuple[str, ...]) -> list[dict]:
    out = []
    for item in items or []:
        if isinstance(item, dict):
            out.append({k: item[k] for k in keys if item.get(k) not in (None, "", [], {})})
    return out


def _metric_inputs(metric: dict) -> dict:
    params = metric.get("type_params") or {}
    out: dict[str, Any] = {}
    measure = params.get("measure")
    if isinstance(measure, dict) and measure.get("name"):
        out["measure"] = measure["name"]
    for key in ("numerator", "denominator"):
        value = params.get(key)
        if isinstance(value, dict) and value.get("name"):
            out[key] = value["name"]
    if params.get("expr"):
        out["expr"] = params["expr"]
    metrics = [m.get("name") for m in params.get("metrics") or [] if isinstance(m, dict) and m.get("name")]
    if metrics:
        out["metrics"] = metrics
    return out


def _filter_text(value: Any) -> str:
    if isinstance(value, dict):
        wheres = value.get("where_filters") or []
        return " AND ".join(str(w.get("where_sql_template") or "") for w in wheres if isinstance(w, dict))
    return str(value or "")


def build_semantic(manifest: dict) -> dict:
    semantic_models = []
    for uid, sm in sorted((manifest.get("semantic_models") or {}).items()):
        sm = sm or {}
        parents = [p for p in (sm.get("depends_on") or {}).get("nodes") or [] if str(p).startswith("model.")]
        semantic_models.append({
            "id": uid,
            "name": sm.get("name") or "",
            "description": sm.get("description") or "",
            "model": parents[0] if parents else str(sm.get("model") or ""),
            "entities": _names(sm.get("entities"), ("name", "type", "expr", "description")),
            "dimensions": _names(sm.get("dimensions"), ("name", "type", "expr", "description")),
            "measures": _names(sm.get("measures"), ("name", "agg", "expr", "description")),
            "default_time_dimension": ((sm.get("defaults") or {}).get("agg_time_dimension") or ""),
        })
    metrics = []
    for uid, metric in sorted((manifest.get("metrics") or {}).items()):
        metric = metric or {}
        metrics.append({
            "id": uid,
            "name": metric.get("name") or "",
            "label": metric.get("label") or "",
            "description": metric.get("description") or "",
            "type": str(metric.get("type") or ""),
            "inputs": _metric_inputs(metric),
            "filter": _filter_text(metric.get("filter")),
            "depends_on": list((metric.get("depends_on") or {}).get("nodes") or []),
        })
    saved_queries = []
    for uid, query in sorted((manifest.get("saved_queries") or {}).items()):
        query = query or {}
        params = query.get("query_params") or {}
        saved_queries.append({
            "id": uid,
            "name": query.get("name") or "",
            "description": query.get("description") or "",
            "metrics": list(params.get("metrics") or []),
            "group_by": list(params.get("group_by") or []),
            "where": _filter_text(params.get("where")),
        })
    return {
        "summary": {
            "semantic_models": len(semantic_models),
            "entities": sum(len(s["entities"]) for s in semantic_models),
            "dimensions": sum(len(s["dimensions"]) for s in semantic_models),
            "measures": sum(len(s["measures"]) for s in semantic_models),
            "metrics": len(metrics),
            "saved_queries": len(saved_queries),
        },
        "semantic_models": semantic_models,
        "metrics": metrics,
        "saved_queries": saved_queries,
    }


# ---------------------------------------------------------------------------
# erd.json
# ---------------------------------------------------------------------------


def build_relationships(erd: dict, metadata: dict) -> dict:
    edges = [
        {
            "from": e.get("from_id", ""),
            "to": e.get("to_id", ""),
            "from_columns": e.get("from_columns") or [],
            "to_columns": e.get("to_columns") or [],
            "cardinality": e.get("cardinality") or "",
            "relationship_type": e.get("relationship_type") or "",
            "declared_by": e.get("label") or "",
        }
        for e in erd.get("edges") or []
    ]
    return {
        "enabled": bool(metadata.get("erd_enabled", True)),
        "algorithms": metadata.get("erd_algos") or [],
        "failed_algorithms": metadata.get("erd_failed_algos") or [],
        "total": len(edges),
        "relationships": edges,
    }


# ---------------------------------------------------------------------------
# brief.json
# ---------------------------------------------------------------------------


def _health_summary(health: dict) -> dict:
    out: dict[str, Any] = {}
    total_issues = 0
    for dim, section in (health.get("dimensions") or {}).items():
        issues, checked = int(section.get("issues") or 0), int(section.get("checked") or 0)
        total_issues += issues
        rules: dict[str, int] = {}
        for f in section.get("findings") or []:
            rules[f.get("rule", "")] = rules.get(f.get("rule", ""), 0) + 1
        out[dim] = {
            "score": max(0, round((1 - issues / checked) * 100)) if checked else 100,
            "issues": issues,
            "checked": checked,
            "top_rules": [
                {"rule": r, "findings": n} for r, n in sorted(rules.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
            ],
        }
    return {
        "issues": total_issues,
        "score_formula": "per dimension: round((1 - issues / checked) * 100), minimum 0",
        "dimensions": out,
    }


def _model_stub(uid: str, node: dict, children: int, layer: str) -> dict:
    stub = {
        "id": uid,
        "layer": layer,
        "materialization": node.get("materialization") or "",
        "downstream": children,
    }
    if node.get("description"):
        stub["description"] = _short(node["description"])
    return stub


def _example(uid: str, node: dict, children: int) -> dict:
    return {"id": uid, "materialization": node.get("materialization") or "", "downstream": children}


def build_brief(
    manifest: dict,
    data: dict,
    tests: dict,
    semantic: dict,
    relationships: dict,
) -> dict:
    nodes: dict = data.get("nodes") or {}
    metadata: dict = data.get("metadata") or {}
    lineage: dict = data.get("lineage") or {}
    children_map: dict = lineage.get("children") or {}
    graph_models = {m["unique_id"]: m for m in ManifestGraph(manifest).models}

    def downstream(uid: str) -> int:
        return sum(1 for c in children_map.get(uid) or [] if not str(c).startswith(("test.", "unit_test.")))

    layers: dict[str, dict] = {layer: {"models": 0, "materializations": {}, "examples": []} for layer in LAYERS}
    model_layer: dict[str, str] = {}
    for uid, model in graph_models.items():
        layer = ManifestGraph.layer(model)
        model_layer[uid] = layer
        section = layers[layer]
        section["models"] += 1
        mat = (nodes.get(uid) or {}).get("materialization") or "unknown"
        section["materializations"][mat] = section["materializations"].get(mat, 0) + 1
    for layer, section in layers.items():
        ranked = sorted((u for u, lyr in model_layer.items() if lyr == layer), key=lambda u: (-downstream(u), u))
        section["examples"] = [_example(u, nodes.get(u) or {}, downstream(u)) for u in ranked[:LAYER_EXAMPLES]]
    layers = {k: v for k, v in layers.items() if v["models"]}

    key_ranked = sorted(
        graph_models,
        key=lambda u: (model_layer.get(u) != "marts", -downstream(u), u),
    )
    key_models = [_model_stub(u, nodes.get(u) or {}, downstream(u), model_layer.get(u, "other")) for u in key_ranked[:BRIEF_TOP]]

    source_groups: dict[str, dict] = {}
    for uid, src in (manifest.get("sources") or {}).items():
        src = src or {}
        group = source_groups.setdefault(
            str(src.get("source_name") or ""),
            {"source": str(src.get("source_name") or ""), "tables": 0, "with_freshness": 0, "used_by_models": 0,
             "database": "", "schema": ""},
        )
        group["tables"] += 1
        group["database"] = group["database"] or str(src.get("database") or "")
        group["schema"] = group["schema"] or str(src.get("schema") or "")
        freshness = src.get("freshness") if isinstance(src.get("freshness"), dict) else {}
        if any((freshness.get(key) or {}).get("count") for key in ("warn_after", "error_after")):
            group["with_freshness"] += 1
        group["used_by_models"] += sum(1 for c in children_map.get(uid) or [] if str(c).startswith("model."))
    sources = sorted(source_groups.values(), key=lambda g: (-g["tables"], g["source"]))

    tsum = tests.get("summary") or {}
    untested = [r["node"] for r in tests.get("nodes") or [] if r["resource_type"] == "model" and not r["data_tests"] and not r["unit_tests"]]
    failing = [r["node"] for r in tests.get("nodes") or [] if r.get("failing")]

    health = _health_summary(data.get("health") or {})
    ssum = semantic.get("summary") or {}

    gaps: list[str] = []
    if not relationships.get("enabled"):
        gaps.append("ERD is disabled for this project; relationships are not extracted.")
    elif not relationships.get("total"):
        gaps.append("No relationships declared (no relationships tests, model contracts with foreign keys or semantic entities).")
    if not ssum.get("semantic_models") and not ssum.get("metrics"):
        gaps.append("No semantic layer: no semantic models or metrics are defined.")
    if tsum.get("models") and tsum.get("models_with_tests", 0) < tsum["models"]:
        gaps.append(f"{tsum['models'] - tsum['models_with_tests']} of {tsum['models']} models have no tests.")
    if tsum.get("models") and tsum.get("models_with_primary_key_test", 0) < tsum["models"]:
        gaps.append(
            f"{tsum['models'] - tsum['models_with_primary_key_test']} of {tsum['models']} models have no primary key (unique) test."
        )
    if not tsum.get("results_available"):
        gaps.append("No test run results in the last build; test status is unknown.")
    undocumented = sum(1 for u in graph_models if not (nodes.get(u) or {}).get("description"))
    if undocumented:
        gaps.append(f"{undocumented} of {len(graph_models)} models have no description.")
    if not data.get("readme"):
        gaps.append("The project has no README.")

    return {
        "project": {
            "name": metadata.get("project_name", ""),
            "adapter": metadata.get("adapter_type", ""),
            "built_at_utc": metadata.get("generated_at", ""),
            "counts": metadata.get("counts") or {},
            "readme": _short(data.get("readme"), README_CHARS),
        },
        "layers": layers,
        "key_models": key_models,
        "sources": {"total_tables": sum(g["tables"] for g in sources), "groups": len(sources), "top": sources[:BRIEF_TOP]},
        "relationships": {
            "enabled": relationships.get("enabled"),
            "total": relationships.get("total", 0),
            "algorithms": relationships.get("algorithms") or [],
            "top": relationships.get("relationships", [])[:BRIEF_TOP],
        },
        "tests": {
            **tsum,
            "untested_models": {"total": len(untested), "top": untested[:BRIEF_TOP]},
            "failing_nodes": {"total": len(failing), "top": failing[:BRIEF_TOP]},
        },
        "health": health,
        "semantic_layer": {
            **ssum,
            "semantic_model_names": [s["name"] for s in semantic.get("semantic_models", [])][:BRIEF_TOP],
            "metric_names": [m["name"] for m in semantic.get("metrics", [])][:BRIEF_TOP],
        },
        "exposures": sorted(
            str((e or {}).get("name") or uid) for uid, e in (manifest.get("exposures") or {}).items()
        )[:BRIEF_TOP],
        "conventions": {
            "layer_detection": "Layer comes from the model folder: staging/stg, intermediate/int, marts/mart; anything else is 'other'.",
            "layer_prefixes": {k: list(v) for k, v in LAYER_PREFIXES.items()},
            "source_directories": list(SOURCE_DIRECTORIES),
            "thresholds": dict(DEFAULT_THRESHOLDS),
        },
        "gaps": gaps,
    }


def _size(doc: dict) -> int:
    return len(json.dumps(doc, separators=(",", ":"), ensure_ascii=False, default=str))


def fit_brief(brief: dict, max_chars: int = BRIEF_MAX_CHARS) -> dict:
    """Shorten the ranked lists until the brief fits one agent response.

    Totals are kept, so a shortened list still says how many items exist; the
    drill-down tools reach every item.
    """
    def lists():
        yield brief.get("relationships", {}), "top"
        yield brief.get("sources", {}), "top"
        yield brief.get("tests", {}).get("untested_models", {}), "top"
        yield brief.get("tests", {}).get("failing_nodes", {}), "top"
        yield brief, "key_models"
        for section in (brief.get("layers") or {}).values():
            yield section, "examples"
        yield brief.get("semantic_layer", {}), "semantic_model_names"
        yield brief.get("semantic_layer", {}), "metric_names"
        yield brief, "exposures"

    while _size(brief) > max_chars:
        candidates = [(holder, key) for holder, key in lists() if len(holder.get(key) or []) > 1]
        if not candidates:
            readme = brief.get("project", {}).get("readme") or ""
            if len(readme) > 200:
                brief["project"]["readme"] = readme[: len(readme) // 2] + "…"
                continue
            break
        holder, key = max(candidates, key=lambda c: _size({"x": c[0][c[1]]}))
        items = holder[key]
        holder[key] = items[: max(1, len(items) // 2)]
        brief["shortened"] = True
    return brief


def build_agent_docs(manifest: dict, data: dict, run_results_path: Path) -> dict[str, dict]:
    """Return ``{"brief": …, "tests": …, "semantic": …, "erd": …}``. Fail-soft per document."""
    metadata = data.get("metadata") or {}
    docs: dict[str, dict] = {}
    try:
        docs["tests"] = build_tests(manifest, data.get("nodes") or {}, load_test_status(run_results_path))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        logger.warning("agent docs: tests skipped: %s", exc)
        docs["tests"] = {"summary": {}, "nodes": []}
    try:
        docs["semantic"] = build_semantic(manifest)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        logger.warning("agent docs: semantic layer skipped: %s", exc)
        docs["semantic"] = {"summary": {}, "semantic_models": [], "metrics": [], "saved_queries": []}
    try:
        docs["erd"] = build_relationships(data.get("erd") or {}, metadata)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        logger.warning("agent docs: relationships skipped: %s", exc)
        docs["erd"] = {"enabled": bool(metadata.get("erd_enabled", True)), "algorithms": [],
                       "failed_algorithms": [], "total": 0, "relationships": []}
    try:
        docs["brief"] = fit_brief(build_brief(manifest, data, docs["tests"], docs["semantic"], docs["erd"]))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        logger.warning("agent docs: brief skipped: %s", exc)
        docs["brief"] = {"project": {"name": metadata.get("project_name", "")}, "gaps": [f"brief failed: {exc}"]}
    return docs
