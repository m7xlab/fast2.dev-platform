"""Admin → Iframe & External Sites: ``app/routers/external_links.py``."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import get_db
from app.routers import external_links
from app.routers.iframes import IFRAMES
from app.security.keycloak import Principal, get_current_principal
from app.services import link_overrides

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
ENGINEER = Principal(
    sub="user-sub",
    username="engineer",
    group_paths=["Data Platform Services/Data_Platform"],
)


class OverrideSession:
    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}

    async def get(self, _model: type, key: Any, **_kwargs: Any) -> Any:
        return self.rows.get(key)

    def add(self, obj: Any) -> None:
        self.rows[obj.path] = obj

    async def delete(self, obj: Any) -> None:
        self.rows.pop(obj.path, None)

    async def commit(self) -> None:
        return None


@pytest.fixture
def session(monkeypatch) -> OverrideSession:
    db = OverrideSession()

    async def _load(_db) -> dict[str, str]:
        return {path: row.url for path, row in db.rows.items()}

    async def _invalidate() -> None:
        return None

    monkeypatch.setattr(external_links, "load_link_overrides", _load)
    monkeypatch.setattr(external_links, "invalidate_link_caches", _invalidate)
    return db


@pytest.fixture
def make_client(session) -> Iterator:
    clients: list[TestClient] = []

    def _make(principal: Principal) -> TestClient:
        app = FastAPI()
        app.include_router(external_links.router)

        async def _db():
            yield session

        app.dependency_overrides[get_db] = _db
        app.dependency_overrides[get_current_principal] = lambda: principal
        client = TestClient(app)
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.close()


def _by_key(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {i["key"]: i for i in items}


def test_lists_builtin_external_links(make_client):
    res = make_client(ADMIN).get("/api/external-links")
    assert res.status_code == 200
    items = _by_key(res.json()["items"])
    assert set(items) == {"data-repository", "bigquery", "google-cloud"}
    assert items["data-repository"]["overridable"] is False
    assert items["bigquery"]["overridable"] is True
    assert items["google-cloud"]["overridable"] is True
    assert items["bigquery"]["override_url"] is None
    assert items["bigquery"]["effective_url"] == items["bigquery"]["default_url"]


def test_repository_link_is_locked(make_client, session):
    res = make_client(ADMIN).put(
        "/api/external-links/data-repository", json={"url": "https://example.com/other"}
    )
    assert res.status_code == 403
    assert session.rows == {}


def test_override_set_and_clear(make_client, session):
    client = make_client(ADMIN)
    url = "https://console.cloud.google.com/bigquery?project=other"
    res = client.put("/api/external-links/bigquery", json={"url": url})
    assert res.status_code == 200
    assert res.json()["effective_url"] == url
    assert session.rows["/bigquery"].updated_by == "administrator"

    items = _by_key(client.get("/api/external-links").json()["items"])
    assert items["bigquery"]["override_url"] == url
    assert items["bigquery"]["effective_url"] == url

    res = client.put("/api/external-links/bigquery", json={"url": None})
    assert res.status_code == 200
    assert res.json()["override_url"] is None
    assert res.json()["effective_url"] == res.json()["default_url"]
    assert "/bigquery" not in session.rows


@pytest.mark.parametrize(
    ("key", "body", "status"),
    [
        ("google-cloud", {"url": "javascript:alert(1)"}, 422),
        ("nope", {"url": "https://example.com"}, 404),
    ],
)
def test_rejects_bad_requests(make_client, key, body, status):
    assert make_client(ADMIN).put(f"/api/external-links/{key}", json=body).status_code == status


def test_non_admin_forbidden(make_client):
    client = make_client(ENGINEER)
    assert client.get("/api/external-links").status_code == 403
    assert (
        client.put("/api/external-links/bigquery", json={"url": "https://example.com"}).status_code
        == 403
    )


def test_effective_url_respects_overridable():
    specs = {s.path: s for s in IFRAMES}
    overrides = {"/bigquery": "https://x.example", "/data-repository": "https://y.example"}
    assert link_overrides.effective_url(specs["/bigquery"], overrides) == "https://x.example"
    assert (
        link_overrides.effective_url(specs["/data-repository"], overrides)
        == specs["/data-repository"].base_url
    )
