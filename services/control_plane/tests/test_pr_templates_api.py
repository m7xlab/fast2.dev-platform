"""Admin → PR descriptions: ``app/routers/pr_templates.py``."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.db import get_db
from app.routers import pr_templates
from app.security.keycloak import Principal, get_current_principal

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
ENGINEER = Principal(sub="user-sub", username="engineer", group_paths=["Data Platform Services/Data_Platform"])


class _Session:
    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}

    async def get(self, _model, key, **_kw):
        return self.rows.get(key)

    def add(self, obj) -> None:
        self.rows[obj.kind] = obj

    async def delete(self, obj) -> None:
        self.rows.pop(obj.kind, None)

    async def commit(self) -> None:
        return None


@pytest.fixture
def make_client(monkeypatch):
    session = _Session()

    async def _no_repo():
        return None

    monkeypatch.setattr(pr_templates, "_repo_template", _no_repo)

    def _make(principal: Principal | None) -> TestClient:
        app = FastAPI()
        app.include_router(pr_templates.router)

        async def _db():
            yield session

        app.dependency_overrides[get_db] = _db
        if principal is None:
            def _anon():
                raise HTTPException(status_code=401, detail="Not authenticated")

            app.dependency_overrides[get_current_principal] = _anon
        else:
            app.dependency_overrides[get_current_principal] = lambda: principal
        return TestClient(app)

    return _make


def test_non_admin_is_rejected(make_client):
    assert make_client(None).get("/api/admin/pr-templates").status_code == 401
    assert make_client(ENGINEER).get("/api/admin/pr-templates").status_code == 403
    assert make_client(ENGINEER).put(
        "/api/admin/pr-templates/config_change", json={"mode": "stored", "body_template": "x"}
    ).status_code == 403


def test_list_save_reset_cycle(make_client):
    c = make_client(ADMIN)
    listed = c.get("/api/admin/pr-templates").json()
    assert {k["kind"] for k in listed["kinds"]} == {"config_change", "rename", "new_project"}
    assert all(k["is_default"] and k["mode"] == "smart" for k in listed["kinds"])

    saved = c.put(
        "/api/admin/pr-templates/config_change",
        json={"mode": "stored", "body_template": "## Summary\n{summary}"},
    ).json()
    assert saved["is_default"] is False and saved["updated_by"] == "administrator"

    again = {k["kind"]: k for k in c.get("/api/admin/pr-templates").json()["kinds"]}
    assert again["config_change"]["mode"] == "stored"

    reset = c.delete("/api/admin/pr-templates/config_change").json()
    assert reset["is_default"] is True


def test_unknown_kind_404(make_client):
    c = make_client(ADMIN)
    assert c.put("/api/admin/pr-templates/nope", json={"mode": "smart", "body_template": "x"}).status_code == 404


def test_preview_renders_sample(make_client):
    c = make_client(ADMIN)
    out = c.post(
        "/api/admin/pr-templates/preview",
        json={"kind": "config_change", "mode": "stored", "body_template": "Hi {project} {files}"},
    ).json()
    assert out["strategy"] == "stored"
    assert "Hi example_project" in out["body"]
    assert out["body"].startswith("<!-- fast2dev:control-plane -->")
