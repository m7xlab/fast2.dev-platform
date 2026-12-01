"""Profile "MCP Hub" endpoint: per-user hub status and connect instructions (hub mocked)."""
from __future__ import annotations

import base64
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.routers import profile
from app.security.keycloak import Principal, get_current_principal
from app.services import mcp_hub

HUB_URL = "https://mcp.example.com/mcp"
ALL_TOOLS = [f"{svc}_tool_{i}" for svc in mcp_hub.SERVICES for i in range(2)]


def _token(aud) -> str:
    seg = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{seg({'alg': 'none'})}.{seg({'aud': aud})}.sig"


HUB_TOKEN = _token(["user-console", mcp_hub.settings.mcp_hub_audience])


def _client(roles: list[str]) -> TestClient:
    app = FastAPI()
    app.include_router(profile.router)
    app.dependency_overrides[get_current_principal] = lambda: Principal(
        sub="user-1", username="tester", realm_roles=roles
    )
    return TestClient(app)


@pytest.fixture(autouse=True)
def _hub(monkeypatch):
    monkeypatch.setattr(settings, "mcp_hub_url", HUB_URL)
    monkeypatch.setattr(settings, "git_provider", "github")
    monkeypatch.setattr(settings, "data_model_repo_url", "https://github.com/acme/dbt.git")
    mcp_hub.reset_cache_for_tests()
    yield
    mcp_hub.reset_cache_for_tests()


def _get(client: TestClient, token: str = HUB_TOKEN, query: str = "") -> dict:
    res = client.get(f"/api/profile/mcp-hub{query}", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    return res.json()


def test_all_services_ready(monkeypatch):
    seen = {}

    async def fake(token: str) -> list[str]:
        seen["token"] = token
        return ALL_TOOLS

    monkeypatch.setattr(mcp_hub, "_hub_tool_names", fake)
    body = _get(_client(["Admin"]))
    assert seen["token"] == HUB_TOKEN
    assert body["enabled"] is True and body["url"] == HUB_URL
    assert body["status"]["state"] == "ready"
    assert [s["state"] for s in body["status"]["services"]] == ["ready"] * 8
    assert HUB_TOKEN not in json.dumps(body)
    claude = next(c for c in body["clients"] if c["key"] == "claude")
    assert claude["steps"][0]["code"] == f"claude mcp add --transport http data-mcp-hub {HUB_URL}"
    codex = next(c for c in body["clients"] if c["key"] == "codex")
    assert [s["code"] for s in codex["steps"]] == [
        f"codex mcp add data-mcp-hub --url {HUB_URL}",
        "codex mcp login data-mcp-hub",
    ]


def test_role_denied_services_explain_the_missing_role(monkeypatch):
    async def fake(token: str) -> list[str]:
        return [t for t in ALL_TOOLS if not t.startswith(("kubernetes_", "airbyte_", "argo_", "datahub_"))]

    monkeypatch.setattr(mcp_hub, "_hub_tool_names", fake)
    rows = {s["key"]: s for s in _get(_client(["Viewer"]))["status"]["services"]}
    assert rows["kubernetes"]["state"] == "denied" and "Admin" in rows["kubernetes"]["reason"]
    assert rows["airbyte"]["state"] == "denied" and "User" in rows["airbyte"]["reason"]
    assert rows["argo"]["state"] == "denied"
    assert rows["datahub"]["state"] == "unavailable"
    assert rows["controlplane"]["state"] == "ready" and rows["controlplane"]["tools"] == 2


def test_user_role_gets_airbyte_but_not_kubernetes(monkeypatch):
    async def fake(token: str) -> list[str]:
        return [t for t in ALL_TOOLS if not t.startswith("kubernetes_")]

    monkeypatch.setattr(mcp_hub, "_hub_tool_names", fake)
    rows = {s["key"]: s for s in _get(_client(["User"]))["status"]["services"]}
    assert rows["airbyte"]["state"] == "ready"
    assert rows["kubernetes"]["state"] == "denied"


def test_hub_down_is_a_clear_error(monkeypatch):
    async def fake(token: str) -> list[str]:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(mcp_hub, "_hub_tool_names", fake)
    status = _get(_client(["Admin"]))["status"]
    assert status["state"] == "error" and "not reachable" in status["message"]
    assert {s["state"] for s in status["services"]} == {"unknown"}


def test_hub_rejecting_the_token_asks_for_new_sign_in(monkeypatch):
    async def fake(token: str) -> list[str]:
        request = httpx.Request("POST", "http://hub/mcp")
        raise httpx.HTTPStatusError("401", request=request, response=httpx.Response(401, request=request))

    monkeypatch.setattr(mcp_hub, "_hub_tool_names", fake)
    status = _get(_client(["Admin"]))["status"]
    assert status["state"] == "error" and "sign in again" in status["message"].lower()


def test_missing_audience_asks_to_sign_in_again_without_calling_the_hub(monkeypatch):
    async def fake(token: str) -> list[str]:
        raise AssertionError("hub must not be called")

    monkeypatch.setattr(mcp_hub, "_hub_tool_names", fake)
    status = _get(_client(["Admin"]), token=_token("user-console"))["status"]
    assert status["state"] == "reauth_required"
    assert "sign in again" in status["message"].lower()


def test_status_is_cached_per_user_and_refresh_bypasses_it(monkeypatch):
    calls = {"n": 0}

    async def fake(token: str) -> list[str]:
        calls["n"] += 1
        return ALL_TOOLS

    monkeypatch.setattr(mcp_hub, "_hub_tool_names", fake)
    client = _client(["Admin"])
    _get(client)
    _get(client)
    assert calls["n"] == 1
    _get(client, query="?refresh=true")
    assert calls["n"] == 2


def test_hub_not_deployed(monkeypatch):
    monkeypatch.setattr(settings, "mcp_hub_url", "")
    body = _get(_client(["Admin"]))
    assert body["enabled"] is False and body["status"]["state"] == "disabled" and body["clients"] == []


def test_git_provider_section_marks_the_configured_one():
    git = mcp_hub.git_providers("github", "https://github.com/acme/dbt.git")
    by = {p["key"]: p for p in git["providers"]}
    assert by["github"]["used"] and by["github"]["url"] == "https://api.githubcopilot.com/mcp/"
    assert not by["gitlab"]["used"] and by["gitlab"]["note"] == "Not used by this platform."
    gitlab = {p["key"]: p for p in mcp_hub.git_providers("gitlab", "https://git.acme.io/data/dbt.git")["providers"]}
    assert gitlab["gitlab"]["url"] == "https://git.acme.io/api/v4/mcp"
    gitea = {p["key"]: p for p in mcp_hub.git_providers("gitea", "https://gitea.acme.io/x/y.git")["providers"]}
    assert gitea["gitea"]["used"] and gitea["gitea"]["url"] == "" and "Coming soon" in gitea["gitea"]["note"]
