"""dbt Project Management RBAC — server-side role matrix.

    capability            administrators  users  viewers
    read (GET ...)        ✅ (group)      ✅     ✅
    edit (PUT files)      ✅              ✅     ❌ 403
    publish (POST)        ✅              ✅     ❌ 403
    rename (POST)         ✅              ✅     ❌ 403
    legacy writes (POST)  ✅              ✅     ❌ 403

Reads are gated on the ``Data_Project_Management`` group; every
mutation additionally carries ``require_can_edit`` (product decision:
Administrators AND Users may edit/publish; Viewers are read-only).
"""
from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.deps import Principal
from app.security.keycloak import get_current_principal
from app.routers import dbt_manage
from app.services.dbt_init import airflow_client, project as dbt_init_project

MGMT_GROUP = "Data Platform Services/Data_Project_Management"

ADMIN = Principal(
    sub="admin-sub",
    username="administrator",
    group_paths=[MGMT_GROUP, "Access Management/Administrators"],
    realm_roles=["consoleAdmin", "Admin"],
)
USER = Principal(
    sub="user-sub",
    username="svc-user",
    group_paths=[MGMT_GROUP, "Access Management/Users"],
    realm_roles=["User", "readwrite"],
)
VIEWER = Principal(
    sub="viewer-sub",
    username="svc-viewer",
    group_paths=[MGMT_GROUP, "Access Management/Viewers"],
    realm_roles=["Viewer"],
)
OUTSIDER = Principal(
    sub="stranger-sub",
    username="stranger",
    group_paths=["Data Platform Services/Data_Catalog"],
    realm_roles=["User"],
)


class _Result(dict):
    """Awaitable dict — stands in for every ProjectManager return value."""

    def __await__(self):  # noqa: ANN204
        async def _gen() -> "_Result":
            return self

        return _gen().__await__()


calls: list[str] = []


class _ExplodingManager:
    """Any call means the RBAC gate let the request through — recorded."""

    def __getattr__(self, name: str) -> Any:
        def _call(*_a: Any, **_kw: Any) -> _Result:
            calls.append(name)
            return _Result()

        return _call


def _client(principal: Principal, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    app = FastAPI()
    app.include_router(dbt_manage.router)
    app.dependency_overrides[get_current_principal] = lambda: principal
    monkeypatch.setattr(dbt_manage, "_manager", lambda: _ExplodingManager())
    monkeypatch.setattr(
        airflow_client, "trigger_dag_run", lambda *a, **k: _Result(ok=True)
    )
    monkeypatch.setattr(
        dbt_init_project, "create_dbt_project", lambda *a, **k: _Result(success=True)
    )

    async def _fake_op(*_a: Any, **_k: Any) -> str:
        return "k8s"

    monkeypatch.setattr(dbt_manage, "require_dbt_operator_enabled", _fake_op)
    calls.clear()
    return TestClient(app)


MUTATIONS: list[tuple[str, str, dict[str, Any] | None]] = [
    ("put", "/api/dbt/manage/projects/p/files/dbt_project", {"raw": "name: p\n"}),
    ("post", "/api/dbt/manage/projects/p/publish", {}),
    ("post", "/api/dbt/manage/projects/p/rename", {"new_name": "q"}),
    ("post", "/api/dbt/manage/projects/p/variables", {"variables": {}}),
    ("post", "/api/dbt/manage/projects/p/profiles", {"profiles": {}}),
    ("post", "/api/dbt/manage/projects/p/owner", {"owner": "x"}),
    ("post", "/api/dbt/manage/projects/p/refresh", {}),
    ("post", "/api/dbt/manage/projects/p/archive", {}),
    ("post", "/api/dbt/manage/projects/p/run", {}),
    ("post", "/api/dbt/manage/projects/p/refresh-schema", {}),
    ("post", "/api/dbt/manage/projects", {"name": "p"}),
    ("patch", "/api/dbt/manage/projects/p", {"fields": {"owner": "x"}}),
    ("delete", "/api/dbt/manage/projects/p/drafts/dbt_project", None),
    ("delete", "/api/dbt/manage/projects/p", None),
]


def _call(client: TestClient, method: str, path: str, payload: dict[str, Any] | None):
    if payload is None:
        return getattr(client, method)(path)
    return getattr(client, method)(path, json=payload)


@pytest.mark.parametrize("method,path,payload", MUTATIONS)
def test_viewer_is_read_only_403(method: str, path: str, payload, monkeypatch):
    client = _client(VIEWER, monkeypatch)
    resp = _call(client, method, path, payload)
    assert resp.status_code == 403
    assert "Administrators or Users" in resp.json()["detail"]
    assert calls == []  # the gate rejects BEFORE any manager call


@pytest.mark.parametrize("principal", [USER, ADMIN])
@pytest.mark.parametrize("method,path,payload", MUTATIONS)
def test_user_and_admin_can_mutate(method: str, path: str, payload, principal, monkeypatch):
    client = _client(principal, monkeypatch)
    resp = _call(client, method, path, payload)
    assert resp.status_code < 400
    assert calls  # the request reached the manager


@pytest.mark.parametrize("principal", [ADMIN, USER, VIEWER])
def test_all_roles_can_read(principal, monkeypatch):
    client = _client(principal, monkeypatch)
    assert client.get("/api/dbt/manage/projects").status_code == 200
    assert client.get("/api/dbt/manage/projects/p/variables").status_code == 200
    assert calls != []


def test_outsider_without_group_403(monkeypatch):
    client = _client(OUTSIDER, monkeypatch)
    assert client.get("/api/dbt/manage/projects").status_code == 403
    assert calls == []
