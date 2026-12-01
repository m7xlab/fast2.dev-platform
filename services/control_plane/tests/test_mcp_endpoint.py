"""MCP endpoint (``/mcp``) — auth gate, tool catalogue and the REST bridge.

A small FastAPI app carries the real ``McpEndpoint`` + session manager and
stub REST routes guarded by the real security dependencies, so the tests
prove that tools run with the caller's own token and permissions. Tokens are
real RS256 JWTs validated against a test JWKS.
"""
from __future__ import annotations

import json
import time
from typing import Any

import pytest
from authlib.jose import JsonWebKey, jwt
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.routing import Route

from app.config import settings
from app.deps import Principal
from app.mcp import McpEndpoint, mcp_lifespan
from app.security import keycloak
from app.security.dependencies import require_can_edit, require_group

MGMT_GROUP = "Data Platform Services/Data_Project_Management"
STREAMING_GROUP = "Data Platform Services/Data_Streaming"
HUB_AUDIENCE = "data-mcp-hub-fast2dev-data-platform"

_KEY = JsonWebKey.generate_key("RSA", 2048, is_private=True, options={"kid": "test"})


def _token(groups: list[str], roles: list[str], aud: Any = HUB_AUDIENCE, exp_in: int = 300) -> str:
    claims = {
        "iss": settings.keycloak_issuer,
        "sub": "user-1",
        "preferred_username": "tester",
        "aud": aud,
        "exp": int(time.time()) + exp_in,
        "groups": groups,
        "realm_access": {"roles": roles},
    }
    return jwt.encode({"alg": "RS256", "kid": "test"}, claims, _KEY).decode()


USER = _token([MGMT_GROUP, STREAMING_GROUP, "Access Management/Users"], ["User"])
VIEWER = _token([MGMT_GROUP, "Access Management/Viewers"], ["Viewer"])
OUTSIDER = _token(["Data Platform Services/Data_Catalog"], ["User"])

staged: list[dict[str, Any]] = []
streaming_calls: list[dict[str, Any]] = []


def _build_app() -> FastAPI:
    app = FastAPI(lifespan=mcp_lifespan)

    @app.get("/api/dbt/manage/projects")
    async def list_projects(_p: Principal = Depends(require_group(MGMT_GROUP))) -> list[dict[str, Any]]:
        return [{"name": f"project_{i}", "level": "DEV"} for i in range(120)]

    @app.put("/api/dbt/manage/projects/{name}/files/{file_id}")
    async def stage(
        name: str,
        file_id: str,
        payload: dict[str, Any],
        principal: Principal = Depends(require_group(MGMT_GROUP)),
        _edit: Principal = Depends(require_can_edit),
    ) -> dict[str, Any]:
        staged.append({"name": name, "file_id": file_id, "by": principal.username, **payload})
        return {"staged": True}

    @app.post("/api/streaming/pipelines", status_code=201)
    async def create_pipeline(
        payload: dict[str, Any], principal: Principal = Depends(require_group(STREAMING_GROUP))
    ) -> dict[str, Any]:
        streaming_calls.append({"op": "create", "by": principal.username, **payload})
        return {"name": payload["name"], "desired_state": "running", "job_id": "42", "start_error": None}

    @app.post("/api/streaming/pipelines/{name}/stop")
    async def stop_pipeline(
        name: str, force: bool = False, _p: Principal = Depends(require_group(STREAMING_GROUP))
    ) -> dict[str, Any]:
        streaming_calls.append({"op": "stop", "name": name, "force": force})
        return {"name": name, "desired_state": "stopped"}

    @app.delete("/api/streaming/pipelines/{name}")
    async def delete_pipeline(name: str, _p: Principal = Depends(require_group(STREAMING_GROUP))) -> dict[str, Any]:
        streaming_calls.append({"op": "delete", "name": name})
        return {"deleted": name}

    endpoint = McpEndpoint()
    app.router.routes.append(Route("/mcp", endpoint=endpoint))
    return app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    async def _jwks() -> dict:
        return {"keys": [_KEY.as_dict(is_private=False)]}

    monkeypatch.setattr(keycloak, "_load_jwks", _jwks)
    staged.clear()
    streaming_calls.clear()
    with TestClient(_build_app()) as test_client:
        yield test_client


def _rpc(client: TestClient, method: str, params: dict[str, Any] | None = None, token: str | None = USER):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/mcp", headers=headers, content=json.dumps(body))


def _call(client: TestClient, name: str, arguments: dict[str, Any], token: str = USER) -> dict[str, Any]:
    response = _rpc(client, "tools/call", {"name": name, "arguments": arguments}, token)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _text(result: dict[str, Any]) -> str:
    return "".join(part.get("text", "") for part in result["content"])


def test_unauthenticated_request_is_rejected(client: TestClient) -> None:
    response = _rpc(client, "tools/list", token=None)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_invalid_and_expired_tokens_are_rejected(client: TestClient) -> None:
    assert _rpc(client, "tools/list", token="not-a-jwt").status_code == 401
    expired = _token([MGMT_GROUP], ["User"], exp_in=-60)
    assert _rpc(client, "tools/list", token=expired).status_code == 401


def test_foreign_audience_is_rejected(client: TestClient) -> None:
    assert _rpc(client, "tools/list", token=_token([MGMT_GROUP], ["User"], aud="someone-else")).status_code == 401


def test_console_audience_is_accepted(client: TestClient) -> None:
    token = _token([MGMT_GROUP], ["User"], aud=[settings.keycloak_audience, "account"])
    assert _rpc(client, "tools/list", token=token).status_code == 200


def test_hub_audience_is_not_widened_for_plain_rest(client: TestClient) -> None:
    response = client.get("/api/dbt/manage/projects", headers={"Authorization": f"Bearer {USER}"})
    assert response.status_code == 401


def test_initialize_and_tool_catalogue(client: TestClient) -> None:
    init = _rpc(
        client,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
    )
    assert init.status_code == 200, init.text
    assert init.json()["result"]["serverInfo"]["name"] == "fast2dev-control-plane"

    listing = _rpc(client, "tools/list", {})
    assert listing.status_code == 200, listing.text
    tools = {t["name"]: t for t in listing.json()["result"]["tools"]}
    for expected in (
        "platform_overview",
        "list_dbt_projects",
        "get_dbt_project",
        "init_dbt_project",
        "publish_dbt_project_changes",
        "run_dbt_project",
        "get_quality_report",
        "list_quality_alerts",
        "search_catalog",
        "get_catalog_node",
        "get_streaming_options",
        "list_streaming_pipelines",
        "get_streaming_pipeline",
        "test_streaming_connection",
        "discover_streaming_tables",
        "create_streaming_pipeline",
        "start_streaming_pipeline",
        "stop_streaming_pipeline",
        "delete_streaming_pipeline",
    ):
        assert expected in tools
    for name, tool in tools.items():
        mutating = tool["annotations"]["readOnlyHint"] is False
        assert mutating == tool["description"].startswith("CHANGES STATE"), name
        assert "ctx" not in tool["inputSchema"].get("properties", {}), name
    assert tools["delete_streaming_pipeline"]["annotations"]["destructiveHint"] is True
    assert tools["stop_streaming_pipeline"]["annotations"]["destructiveHint"] is False


def test_read_tool_uses_caller_token_and_caps_output(client: TestClient) -> None:
    result = _call(client, "list_dbt_projects", {"limit": 5})
    assert not result.get("isError")
    payload = json.loads(_text(result))
    assert payload["total"] == 120
    assert len(payload["projects"]) == 5
    assert "truncated" in payload

    filtered = json.loads(_text(_call(client, "list_dbt_projects", {"search": "project_11"})))
    assert filtered["total"] == 11


def test_read_tool_denied_outside_group(client: TestClient) -> None:
    result = _call(client, "list_dbt_projects", {}, token=OUTSIDER)
    assert result["isError"] is True
    assert "permission denied" in _text(result)


def test_write_tool_enforces_edit_permission(client: TestClient) -> None:
    arguments = {"name": "sales", "file_id": "dbt_project", "raw": "name: sales\n", "base_sha": "abc"}

    denied = _call(client, "stage_dbt_project_file_edit", arguments, token=VIEWER)
    assert denied["isError"] is True
    assert "permission denied" in _text(denied)
    assert staged == []

    allowed = _call(client, "stage_dbt_project_file_edit", arguments)
    assert not allowed.get("isError")
    assert staged == [
        {"name": "sales", "file_id": "dbt_project", "by": "tester", "raw": "name: sales\n", "patches": None, "base_sha": "abc"}
    ]


def test_streaming_tools_forward_to_the_streaming_api(client: TestClient) -> None:
    arguments = {
        "name": "orders_cdc",
        "source_type": "postgres",
        "source": {"host": "db.internal", "port": 5432, "database": "shop", "tables": ["public.orders"]},
        "username": "cdc_reader",
        "password": "s3cret-value",
    }
    created = _call(client, "create_streaming_pipeline", arguments)
    assert not created.get("isError")
    assert "s3cret-value" not in _text(created)
    assert streaming_calls == [
        {
            "op": "create",
            "by": "tester",
            "name": "orders_cdc",
            "description": None,
            "source_type": "postgres",
            "source": arguments["source"],
            "credentials": {"username": "cdc_reader", "password": "s3cret-value"},
            "sink": {},
            "start": True,
        }
    ]

    _call(client, "stop_streaming_pipeline", {"name": "orders_cdc", "force": True})
    _call(client, "delete_streaming_pipeline", {"name": "orders_cdc"})
    assert streaming_calls[1:] == [
        {"op": "stop", "name": "orders_cdc", "force": True},
        {"op": "delete", "name": "orders_cdc"},
    ]


def test_streaming_tools_denied_outside_group(client: TestClient) -> None:
    result = _call(client, "delete_streaming_pipeline", {"name": "orders_cdc"}, token=OUTSIDER)
    assert result["isError"] is True
    assert "permission denied" in _text(result)
    assert streaming_calls == []


def test_write_tool_validates_arguments(client: TestClient) -> None:
    result = _call(client, "stage_dbt_project_file_edit", {"name": "sales", "file_id": "dbt_project"})
    assert result["isError"] is True
    assert staged == []


def test_mcp_route_is_not_shadowed_by_the_spa() -> None:
    from app.main import app as real_app

    response = TestClient(real_app).post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/json")
    paths = [getattr(r, "path", None) for r in real_app.router.routes]
    if "/{full_path:path}" in paths:
        assert paths.index("/mcp") < paths.index("/{full_path:path}")
