"""Admin → Workspaces: the JupyterHub admin page embedded in the Administrator panel."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import admin
from app.security.keycloak import Principal, get_current_principal

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
ENGINEER = Principal(sub="user-sub", username="engineer", group_paths=["Data Platform Services/Data_Platform"])


def _client(principal: Principal) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_current_principal] = lambda: principal
    return TestClient(app)


@pytest.mark.parametrize("configured,expected", [
    ("https://ide.data.example.com/hub/admin", "https://ide.data.example.com/hub/admin"),
    ("https://ide.data.example.com/admin", "https://ide.data.example.com/hub/admin"),
    ("https://ide.data.example.com/admin/", "https://ide.data.example.com/hub/admin"),
])
def test_admin_gets_the_hub_admin_page(monkeypatch, configured, expected):
    monkeypatch.setenv("DATA_MANIPULATION_ADMIN_URL", configured)
    body = _client(ADMIN).get("/api/admin/workspaces/iframe").json()
    assert body["base_url"] == expected
    assert body["configured"] is True
    assert body["label"] == "Workspaces"


@pytest.mark.parametrize("configured", ["", "http://data-manipulation-coder-admin.data-manipulation.svc.cluster.local"])
def test_not_configured_without_a_public_ide(monkeypatch, configured):
    monkeypatch.setenv("DATA_MANIPULATION_ADMIN_URL", configured)
    body = _client(ADMIN).get("/api/admin/workspaces/iframe").json()
    assert body == {"base_url": "", "label": "Workspaces",
                    "hint": "IDE workspaces: users, running servers, start and stop.", "configured": False}


def test_engineers_cannot_open_it(monkeypatch):
    monkeypatch.setenv("DATA_MANIPULATION_ADMIN_URL", "https://ide.data.example.com/hub/admin")
    assert _client(ENGINEER).get("/api/admin/workspaces/iframe").status_code == 403
