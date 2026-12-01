"""MCP tools for platform stats, quality/catalog control and project management forward to the REST API."""
from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import FastAPI, Request
from starlette.routing import Route
from starlette.testclient import TestClient

from app.mcp import McpEndpoint, mcp_lifespan
from app.security import keycloak

from test_mcp_endpoint import _KEY, _call, _rpc, _text

calls: list[dict[str, Any]] = []

PLATFORM = {
    "refresh_seconds": 120,
    "sources": {
        "cicd": {
            "up": True,
            "last_success": "2026-11-27T06:00:00+00:00",
            "metrics": [
                {
                    "metric": "fast2dev_cicd_runs",
                    "help": "runs",
                    "series": [{"template": f"t{i}", "phase": "Succeeded", "value": float(i)} for i in range(30)],
                }
            ],
        }
    },
}


def _build_app() -> FastAPI:
    app = FastAPI(lifespan=mcp_lifespan)

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def record(path: str, request: Request) -> Any:
        raw = await request.body()
        calls.append(
            {
                "method": request.method,
                "path": f"/api/{path}",
                "query": dict(request.query_params),
                "body": json.loads(raw) if raw else None,
            }
        )
        if path == "stats/platform":
            return PLATFORM
        if path.startswith("stats/finops/views/"):
            return {"view": path.rsplit("/", 1)[-1], "rows": [{"n": i} for i in range(80)], "count": 80}
        return {"ok": True}

    app.router.routes.append(Route("/mcp", endpoint=McpEndpoint()))
    return app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    async def _jwks() -> dict:
        return {"keys": [_KEY.as_dict(is_private=False)]}

    monkeypatch.setattr(keycloak, "_load_jwks", _jwks)
    calls.clear()
    with TestClient(_build_app()) as test_client:
        yield test_client


def _last() -> dict[str, Any]:
    return calls[-1]


def test_catalogue_has_control_tools_with_right_hints(client: TestClient) -> None:
    tools = {t["name"]: t for t in _rpc(client, "tools/list", {}).json()["result"]["tools"]}
    assert len(tools) == 57
    destructive = {"delete_dbt_project", "remove_quality_project", "remove_catalog_project", "delete_streaming_pipeline"}
    for name, tool in tools.items():
        assert tool["annotations"]["destructiveHint"] is (name in destructive), name
    for name in ("get_platform_stats", "get_finops_report", "get_quality_notifications"):
        assert tools[name]["annotations"]["readOnlyHint"] is True


def test_platform_stats_caps_series(client: TestClient) -> None:
    summary = json.loads(_text(_call(client, "get_platform_stats", {})))
    metric = summary["sources"]["cicd"]["metrics"][0]
    assert metric["series_total"] == 30 and len(metric["series"]) == 5
    assert _last()["query"] == {}

    one = json.loads(_text(_call(client, "get_platform_stats", {"source": "cicd", "search": "t2", "limit": 50})))
    metric = one["sources"]["cicd"]["metrics"][0]
    assert metric["series_total"] == 11 and len(metric["series"]) == 11
    assert _last()["query"] == {"source": "cicd"}


def test_finops_report_routes_and_filters(client: TestClient) -> None:
    _call(client, "get_finops_report", {"filters": {"range": "7d", "project": "p1"}})
    assert _last()["path"] == "/api/stats/finops/summary" and _last()["query"] == {"range": "7d", "project": "p1"}

    view = json.loads(_text(_call(client, "get_finops_report", {"report": "cost_by_user", "limit": 10})))
    assert _last()["path"] == "/api/stats/finops/views/cost_by_user"
    assert len(view["rows"]) == 10 and "rows_truncated" in view

    bad = _call(client, "get_finops_report", {"filters": {"nope": "x"}})
    assert bad["isError"] is True


@pytest.mark.parametrize(
    ("tool", "arguments", "method", "path", "query", "body"),
    [
        ("update_quality_settings", {"name": "p", "cron": "0 6 * * *", "enabled": False}, "PATCH",
         "/api/f2dq/projects/p/settings", {}, {"cron": "0 6 * * *", "enabled": False}),
        ("update_quality_settings", {"name": "p", "table_samples_enabled": False}, "PATCH",
         "/api/f2dq/projects/p/settings", {}, {"table_samples_enabled": False}),
        ("scan_quality_projects", {}, "POST", "/api/f2dq/scan-all", {}, None),
        ("scan_quality_projects", {"name": "p"}, "POST", "/api/f2dq/projects/p/scan", {}, None),
        ("remove_quality_project", {"name": "p", "purge_reports": False}, "DELETE",
         "/api/f2dq/projects/p", {"purge_reports": "false"}, None),
        ("regenerate_quality_report", {"name": "p"}, "POST", "/api/f2dq/projects/p/regenerate", {}, None),
        ("regenerate_quality_report", {"name": "p", "start_date": "2026-11-01", "end_date": "2026-11-07"}, "POST",
         "/api/f2dq/projects/p/regenerate", {}, {"start_date": "2026-11-01", "end_date": "2026-11-07"}),
        ("get_quality_notifications", {}, "GET", "/api/f2dq/notifications", {}, None),
        ("update_quality_notifications",
         {"webhook": {"enabled": False, "events": []}, "email": {"enabled": True, "recipients": ["a@example.com"], "events": ["test"]}},
         "PUT", "/api/f2dq/notifications", {},
         {"webhook": {"enabled": False, "events": []}, "email": {"enabled": True, "recipients": ["a@example.com"], "events": ["test"]}}),
        ("send_quality_test_notification", {"channel": "email"}, "POST", "/api/f2dq/notifications/test", {}, {"channel": "email"}),
        ("scan_catalog_projects", {}, "POST", "/api/f2dc/scan-all", {}, None),
        ("remove_catalog_project", {"name": "p"}, "DELETE", "/api/f2dc/projects/p", {"purge_reports": "true"}, None),
        ("update_dbt_project_profiles", {"name": "p", "profiles": {"p": {"target": "dev"}}}, "POST",
         "/api/dbt/manage/projects/p/profiles", {}, {"profiles": {"p": {"target": "dev"}}}),
        ("rename_dbt_project", {"name": "p", "new_name": "q"}, "POST", "/api/dbt/manage/projects/p/rename", {},
         {"new_name": "q", "keep_original": False, "create_pr": True}),
        ("refresh_dbt_project_schema", {"name": "p"}, "POST", "/api/dbt/manage/projects/p/refresh-schema", {}, None),
        ("refresh_dbt_repository", {}, "POST", "/api/dbt/manage/repository/refresh", {}, None),
        ("delete_dbt_project", {"name": "p"}, "DELETE", "/api/dbt/manage/projects/p", {}, None),
        ("get_quality_report", {"name": "p", "report": "table_samples"}, "GET",
         "/api/f2dq/projects/p/table_samples", {"warmup": "1"}, None),
    ],
)
def test_control_tools_forward(client: TestClient, tool, arguments, method, path, query, body) -> None:
    result = _call(client, tool, arguments)
    assert not result.get("isError"), _text(result)
    assert _last() == {"method": method, "path": path, "query": query, "body": body}


def test_schedule_tool_needs_a_value(client: TestClient) -> None:
    result = _call(client, "update_quality_settings", {"name": "p"})
    assert result["isError"] is True and calls == []


def test_platform_stats_endpoint_shapes_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from app.routers import stats
    from app.services import platform_metrics as pm

    monkeypatch.setattr(pm, "_snapshot", {"cicd": [("m", "help", ["template", "phase"], [(["a", "Succeeded"], 3.0)])]})
    monkeypatch.setattr(pm, "_health", {"cicd": {"up": 1, "last_success": 1_800_000_000.0, "duration": 0.1}})
    out = asyncio.run(stats.platform_stats(source="cicd", _p=None))
    assert list(out["sources"]) == ["cicd"]
    assert out["sources"]["cicd"]["metrics"] == [
        {"metric": "m", "help": "help", "series": [{"template": "a", "phase": "Succeeded", "value": 3.0}]}
    ]
    assert out["sources"]["cicd"]["up"] is True and out["sources"]["cicd"]["last_success"].startswith("2027-01-15")
    with pytest.raises(Exception) as err:
        asyncio.run(stats.platform_stats(source="nope", _p=None))
    assert getattr(err.value, "status_code", None) == 404
