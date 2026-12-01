"""Admin → StackGres: the StackGres web console embedded in the Administrator panel."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.routers import admin
from app.security.keycloak import Principal, get_current_principal

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
ENGINEER = Principal(sub="user-sub", username="engineer", group_paths=["Data Platform Services/Data_Platform"])


def _client(principal: Principal) -> TestClient:
    app = FastAPI()
    app.include_router(admin.router)
    app.dependency_overrides[get_current_principal] = lambda: principal
    return TestClient(app)


def test_admin_gets_the_console_url(monkeypatch):
    monkeypatch.setattr(settings, "stackgres_admin_url", None)
    monkeypatch.setenv("STACKGRES_ADMIN_URL", "https://stackgres.data.example.com/")
    body = _client(ADMIN).get("/api/admin/stackgres/iframe").json()
    assert body["base_url"] == "https://stackgres.data.example.com/"
    assert body["configured"] is True
    assert body["label"] == "StackGres"
    assert body["theme_sync"] == "stackgres"


def test_not_configured_without_url(monkeypatch):
    monkeypatch.setattr(settings, "stackgres_admin_url", None)
    monkeypatch.delenv("STACKGRES_ADMIN_URL", raising=False)
    body = _client(ADMIN).get("/api/admin/stackgres/iframe").json()
    assert body["base_url"] == "" and body["configured"] is False


def test_engineers_cannot_open_it(monkeypatch):
    monkeypatch.setenv("STACKGRES_ADMIN_URL", "https://stackgres.data.example.com/")
    assert _client(ENGINEER).get("/api/admin/stackgres/iframe").status_code == 403
