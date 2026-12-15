"""MCP catalog tools for agents: brief, health, tests, relationships, semantic layer, impact."""
from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from starlette.routing import Route
from starlette.testclient import TestClient

from app.mcp import McpEndpoint, mcp_lifespan
from app.security import keycloak

from test_mcp_endpoint import _KEY, _call, _text

LINEAGE = {
    "parents": {
        "source.p.s.raw": [],
        "model.p.stg": ["source.p.s.raw"],
        "model.p.int": ["model.p.stg"],
        "model.p.mart": ["model.p.int", "model.p.stg"],
        "test.p.unique_mart": ["model.p.mart"],
    },
    "children": {
        "source.p.s.raw": ["model.p.stg"],
        "model.p.stg": ["model.p.int", "model.p.mart"],
        "model.p.int": ["model.p.mart"],
        "model.p.mart": ["test.p.unique_mart"],
    },
}
DOCS: dict[str, Any] = {
    "brief": {"project": {"name": "p"}, "gaps": ["No semantic layer: no semantic models or metrics are defined."]},
    "lineage": LINEAGE,
    "health": {
        "dimensions": {
            "testing": {"issues": 2, "checked": 4, "findings": [
                {"rule": "missing_primary_key_tests", "node": "model.p.stg", "message": "m", "docs_url": "u"},
                {"rule": "missing_primary_key_tests", "node": "model.p.int", "message": "m", "docs_url": "u"},
            ]},
            "modeling": {"issues": 1, "checked": 4, "findings": [
                {"rule": "rejoining_of_upstream_concepts", "node": "model.p.mart", "message": "m", "docs_url": "u"},
            ]},
        },
    },
    "tests": {
        "summary": {"models": 3},
        "nodes": [
            {"node": f"model.p.m{i}", "data_tests": [{"id": "t"}] if i % 2 else [], "unit_tests": [],
             "failing": ["t"] if i == 1 else []}
            for i in range(60)
        ],
    },
    "erd": {
        "enabled": True,
        "algorithms": ["test_relationship"],
        "relationships": [
            {"from": "model.p.orders", "to": "model.p.customers"},
            {"from": "model.p.items", "to": "model.p.orders"},
            {"from": "model.p.items", "to": "model.p.products"},
        ],
    },
    "semantic": {
        "summary": {"semantic_models": 1, "metrics": 2},
        "semantic_models": [{"name": "orders", "entities": [{"name": "order"}]}],
        "metrics": [{"name": "revenue"}, {"name": "order_count"}],
        "saved_queries": [],
    },
}


def _build_app() -> FastAPI:
    app = FastAPI(lifespan=mcp_lifespan)

    @app.get("/api/f2dc/projects/{name}/api/v1/{doc}.json")
    async def doc(name: str, doc: str) -> Any:
        if name != "p" or doc not in DOCS:
            raise HTTPException(status_code=404, detail="api path not found")
        return DOCS[doc]

    app.router.routes.append(Route("/mcp", endpoint=McpEndpoint()))
    return app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    async def _jwks() -> dict:
        return {"keys": [_KEY.as_dict(is_private=False)]}

    monkeypatch.setattr(keycloak, "_load_jwks", _jwks)
    with TestClient(_build_app()) as test_client:
        yield test_client


def _json(client: TestClient, tool: str, arguments: dict[str, Any]) -> Any:
    result = _call(client, tool, arguments)
    assert not result.get("isError"), _text(result)
    return json.loads(_text(result))


def test_brief_is_returned_as_is(client: TestClient) -> None:
    assert _json(client, "get_catalog_project_brief", {"project": "p"}) == DOCS["brief"]


def test_missing_document_explains_rebuild(client: TestClient) -> None:
    result = _call(client, "get_catalog_project_brief", {"project": "other"})
    assert result["isError"] is True and "regenerate_catalog" in _text(result)


def test_health_summary_and_filtered_findings(client: TestClient) -> None:
    summary = _json(client, "get_catalog_health", {"project": "p"})
    assert summary["dimensions"]["testing"] == {
        "score": 50, "issues": 2, "checked": 4, "rules": {"missing_primary_key_tests": 2}
    }
    found = _json(client, "get_catalog_health", {"project": "p", "rule": "missing_primary_key_tests", "limit": 1})
    assert found["total"] == 2 and found["next_offset"] == 1
    assert "docs_url" not in found["findings"][0] and found["findings"][0]["dimension"] == "testing"
    by_node = _json(client, "get_catalog_health", {"project": "p", "node": "mart"})
    assert [f["rule"] for f in by_node["findings"]] == ["rejoining_of_upstream_concepts"]


def test_tests_are_paged_until_the_end(client: TestClient) -> None:
    seen, offset = [], 0
    while True:
        page = _json(client, "get_catalog_tests", {"project": "p", "offset": offset, "limit": 25})
        seen += [n["node"] for n in page["nodes"]]
        if "next_offset" not in page:
            break
        offset = page["next_offset"]
    assert len(seen) == 60 and len(set(seen)) == 60
    assert _json(client, "get_catalog_tests", {"project": "p", "untested_only": True})["total"] == 30
    assert _json(client, "get_catalog_tests", {"project": "p", "failing_only": True})["nodes"][0]["node"] == "model.p.m1"


def test_relationships_for_one_model_both_directions(client: TestClient) -> None:
    out = _json(client, "get_catalog_relationships", {"project": "p", "node": "model.p.orders"})
    assert out["total"] == 2 and out["algorithms"] == ["test_relationship"]


def test_semantic_layer_names_and_definitions(client: TestClient) -> None:
    names = _json(client, "get_catalog_semantic_layer", {"project": "p"})
    assert names["metrics"] == ["revenue", "order_count"] and names["summary"]["metrics"] == 2
    full = _json(client, "get_catalog_semantic_layer", {"project": "p", "kind": "metrics", "name": "rev"})
    assert full["metrics"] == [{"name": "revenue"}]


def test_impact_downstream_and_upstream(client: TestClient) -> None:
    down = _json(client, "get_catalog_impact", {"project": "p", "node_id": "source.p.s.raw"})
    assert [(n["id"], n["distance"]) for n in down["nodes"]] == [
        ("model.p.stg", 1), ("model.p.int", 2), ("model.p.mart", 2)
    ]
    assert down["max_distance"] == 2 and down["by_type"] == {"model": 3}
    with_tests = _json(client, "get_catalog_impact", {"project": "p", "node_id": "model.p.stg", "include_tests": True})
    assert with_tests["by_type"] == {"model": 2, "test": 1}
    up = _json(client, "get_catalog_impact", {"project": "p", "node_id": "model.p.mart", "direction": "upstream", "depth": 1})
    assert {n["id"] for n in up["nodes"]} == {"model.p.int", "model.p.stg"}
    bad = _call(client, "get_catalog_impact", {"project": "p", "node_id": "model.p.nope"})
    assert bad["isError"] is True and "search_catalog" in _text(bad)
