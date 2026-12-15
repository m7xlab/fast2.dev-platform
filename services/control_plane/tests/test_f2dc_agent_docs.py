"""f2dc agent documents: brief, tests, semantic layer and relationships in ``api/v1/``."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app.f2dc_engine.agent import build_brief, build_semantic, build_tests, load_test_status
from app.f2dc_engine.generate import generate

FIXTURE = Path(__file__).parent / "fixtures" / "f2dc_erd_shop"
PKG = "model.erd_shop"


@pytest.fixture
def shop_docs(tmp_path: Path) -> dict[str, dict]:
    project = tmp_path / "erd_shop"
    shutil.copytree(FIXTURE, project)
    out = tmp_path / "out"
    assert generate(project, out_dir=out).ok
    api = out / "api" / "v1"
    docs = {n: json.loads((api / f"{n}.json").read_text()) for n in ("brief", "tests", "semantic", "erd")}
    for name in docs:
        assert (api / "schema" / f"{name}.schema.json").is_file()
    payload = json.loads((out / "f2dc-data.json").read_text())
    assert "agent" not in payload
    return docs


def test_documents_are_written_with_schema(shop_docs: dict[str, dict]) -> None:
    for name, doc in shop_docs.items():
        assert doc["$schema"] == f"schema/{name}.schema.json"


def test_relationships_cover_all_declaring_sources(shop_docs: dict[str, dict]) -> None:
    erd = shop_docs["erd"]
    assert erd["enabled"] is True and erd["total"] == 3
    by_target = {r["to"]: r for r in erd["relationships"]}
    assert by_target[f"{PKG}.dim_customers"]["declared_by"] == "relationships test"
    assert by_target[f"{PKG}.dim_stores"]["from_columns"] == ["store_id"]


def test_semantic_layer_from_real_manifest(shop_docs: dict[str, dict]) -> None:
    semantic = shop_docs["semantic"]
    orders = next(s for s in semantic["semantic_models"] if s["name"] == "orders")
    assert orders["model"] == f"{PKG}.fct_orders"
    assert {e["name"] for e in orders["entities"]} == {"order", "store"}
    assert orders["measures"] == [{"name": "revenue", "agg": "sum", "expr": "amount"}]
    assert semantic["summary"]["semantic_models"] == 2


def test_brief_is_complete_and_reports_gaps(shop_docs: dict[str, dict]) -> None:
    brief = shop_docs["brief"]
    assert brief["project"]["adapter"] == "duckdb"
    assert brief["layers"]["other"]["models"] == 5
    assert brief["relationships"]["total"] == 3
    assert brief["semantic_layer"]["semantic_model_names"] == ["orders", "stores"]
    assert set(brief["health"]["dimensions"]) >= {"testing", "documentation"}
    assert brief["conventions"]["source_directories"] == ["staging", "sources"]
    assert any("no description" in g for g in brief["gaps"])
    assert any("test run results" in g for g in brief["gaps"])


def _manifest() -> dict:
    model = lambda name, path: {  # noqa: E731
        "name": name,
        "fqn": ["p", *path, name],
        "description": "",
        "config": {"materialized": "table"},
        "depends_on": {"nodes": []},
    }
    nodes = {
        "model.p.stg_orders": model("stg_orders", ["staging"]),
        "model.p.orders": {**model("orders", ["marts"]), "depends_on": {"nodes": ["model.p.stg_orders"]}},
        "test.p.unique_orders_id.1": {
            "attached_node": "model.p.orders",
            "column_name": "id",
            "test_metadata": {"name": "unique", "kwargs": {}},
            "depends_on": {"nodes": ["model.p.orders"]},
        },
        "test.p.relationships_orders_customer.2": {
            "attached_node": "model.p.orders",
            "column_name": "customer_id",
            "test_metadata": {"name": "relationships", "kwargs": {"to": "ref('customers')", "field": "id"}},
            "depends_on": {"nodes": ["model.p.orders"]},
        },
    }
    return {
        "nodes": nodes,
        "sources": {
            "source.p.shop.raw_orders": {
                "source_name": "shop",
                "freshness": {"warn_after": {"count": 12, "period": "hour"}},
            },
            "source.p.shop.raw_items": {"source_name": "shop", "freshness": {"warn_after": {"count": None}}},
        },
        "unit_tests": {
            "unit_test.p.orders.totals": {"name": "totals", "depends_on": {"nodes": ["model.p.orders"]}},
        },
        "metrics": {
            "metric.p.revenue": {
                "name": "revenue",
                "type": "simple",
                "type_params": {"measure": {"name": "amount"}},
                "filter": {"where_filters": [{"where_sql_template": "{{ Dimension('order__status') }} = 'paid'"}]},
                "depends_on": {"nodes": ["semantic_model.p.orders"]},
            },
        },
        "saved_queries": {
            "saved_query.p.daily": {
                "name": "daily",
                "query_params": {"metrics": ["revenue"], "group_by": ["TimeDimension('metric_time', 'day')"]},
            },
        },
    }


def _nodes() -> dict:
    cols = [{"name": "id"}, {"name": "customer_id"}, {"name": "amount"}]
    return {
        "model.p.stg_orders": {"name": "stg_orders", "resource_type": "model", "columns": [], "materialization": "view"},
        "model.p.orders": {"name": "orders", "resource_type": "model", "columns": cols, "materialization": "table"},
        "source.p.shop.raw_orders": {"name": "raw_orders", "resource_type": "source", "columns": []},
    }


def test_tests_document_coverage_and_status(tmp_path: Path) -> None:
    run_results = tmp_path / "run_results.json"
    run_results.write_text(json.dumps({"results": [
        {"unique_id": "test.p.unique_orders_id.1", "status": "pass"},
        {"unique_id": "test.p.relationships_orders_customer.2", "status": "fail", "failures": 3},
        {"unique_id": "unit_test.p.orders.totals", "status": "success"},
        {"unique_id": "model.p.orders", "status": "success"},
    ]}))
    status = load_test_status(run_results)
    assert set(status) == {"test.p.unique_orders_id.1", "test.p.relationships_orders_customer.2", "unit_test.p.orders.totals"}

    doc = build_tests(_manifest(), _nodes(), status)
    orders = next(n for n in doc["nodes"] if n["node"] == "model.p.orders")
    assert orders["columns_total"] == 3 and orders["columns_tested"] == 2
    assert orders["untested_columns"] == ["amount"]
    assert orders["has_primary_key_test"] is True
    assert orders["failing"] == ["test.p.relationships_orders_customer.2"]
    rel = next(t for t in orders["data_tests"] if t["type"] == "relationships")
    assert rel["to"] == "ref('customers')" and rel["failures"] == 3
    assert orders["unit_tests"] == [{"id": "unit_test.p.orders.totals", "name": "totals", "status": "pass", "failures": 0}]
    summary = doc["summary"]
    assert summary["models"] == 2 and summary["models_with_tests"] == 1 and summary["model_coverage_pct"] == 50
    assert summary["last_run"]["fail"] == 1 and summary["last_run"]["pass"] == 2
    assert load_test_status(tmp_path / "missing.json") == {}


def test_semantic_metrics_and_saved_queries() -> None:
    doc = build_semantic(_manifest())
    metric = doc["metrics"][0]
    assert metric["inputs"] == {"measure": "amount"}
    assert metric["filter"] == "{{ Dimension('order__status') }} = 'paid'"
    assert doc["saved_queries"][0]["metrics"] == ["revenue"]


def test_brief_layers_sources_and_key_models() -> None:
    manifest = _manifest()
    nodes = _nodes()
    data = {
        "nodes": nodes,
        "metadata": {"project_name": "p", "erd_enabled": True},
        "lineage": {"children": {"model.p.stg_orders": ["model.p.orders"], "source.p.shop.raw_orders": ["model.p.stg_orders"]}},
        "health": {"dimensions": {"testing": {"issues": 5, "checked": 2, "findings": [{"rule": "r"}]}}},
        "readme": "",
    }
    tests = build_tests(manifest, nodes, {})
    brief = build_brief(manifest, data, tests, build_semantic(manifest), {"enabled": True, "total": 0, "relationships": []})
    assert brief["layers"]["staging"]["models"] == 1 and brief["layers"]["marts"]["models"] == 1
    assert brief["key_models"][0]["id"] == "model.p.orders"
    shop = brief["sources"]["top"][0]
    assert shop["tables"] == 2 and shop["with_freshness"] == 1 and shop["used_by_models"] == 1
    assert brief["health"]["dimensions"]["testing"]["score"] == 0
    assert brief["semantic_layer"]["metric_names"] == ["revenue"]
    assert any(g.startswith("No relationships declared") for g in brief["gaps"])
    assert not any(g.startswith("No semantic layer") for g in brief["gaps"])


def test_brief_stays_bounded_on_large_projects() -> None:
    count = 5000
    nodes: dict = {}
    manifest_nodes: dict = {}
    children: dict = {}
    for i in range(count):
        layer = ("staging", "intermediate", "marts")[i % 3]
        uid = f"model.big.m{i}"
        manifest_nodes[uid] = {"name": f"m{i}", "fqn": ["big", layer, f"m{i}"], "config": {"materialized": "view"},
                               "depends_on": {"nodes": [f"model.big.m{i - 1}"] if i else []}}
        nodes[uid] = {"name": f"m{i}", "resource_type": "model", "columns": [{"name": "id"}], "materialization": "view",
                      "description": "x" * 1000}
        if i:
            children.setdefault(f"model.big.m{i - 1}", []).append(uid)
    manifest = {"nodes": manifest_nodes}
    data = {"nodes": nodes, "metadata": {"project_name": "big"}, "lineage": {"children": children}, "health": {}, "readme": ""}
    tests = build_tests(manifest, nodes, {})
    brief = build_brief(manifest, data, tests, build_semantic(manifest), {"enabled": True, "total": 0, "relationships": []})
    assert sum(section["models"] for section in brief["layers"].values()) == count
    assert brief["tests"]["untested_models"]["total"] == count
    assert len(json.dumps(brief)) < 24_000


def test_fit_brief_shortens_lists_but_keeps_totals() -> None:
    from app.f2dc_engine.agent import fit_brief

    long = "y" * 300
    brief = {
        "project": {"readme": "r" * 3000},
        "relationships": {"total": 400, "top": [{"from": long, "to": long}] * 15},
        "sources": {"top": [{"source": long}] * 15},
        "key_models": [{"id": long, "description": long}] * 15,
        "layers": {"marts": {"models": 900, "examples": [{"id": long}] * 8}},
        "tests": {"untested_models": {"total": 50, "top": [long] * 15}, "failing_nodes": {"total": 0, "top": []}},
    }
    out = fit_brief(brief, max_chars=12_000)
    assert len(json.dumps(out, separators=(",", ":"))) <= 12_000
    assert out["shortened"] is True
    assert out["relationships"]["total"] == 400 and out["layers"]["marts"]["models"] == 900
    assert out["relationships"]["top"] and out["key_models"]


def test_malformed_erd_does_not_sink_the_build():
    from app.f2dc_engine.agent import build_agent_docs

    docs = build_agent_docs({"nodes": {}, "sources": {}}, {"metadata": {}, "nodes": {}, "erd": {"edges": ["bad"]}},
                            Path("/nonexistent/run_results.json"))
    assert docs["erd"]["relationships"] == [] and docs["erd"]["total"] == 0
    assert "brief" in docs
