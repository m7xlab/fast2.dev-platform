"""f2dq / f2dc RBAC capability matrix (Administrators / Users / Viewers).

Proves the role matrix is enforced SERVER-SIDE, not just in the UI:

  capability          administrators  users  viewers
  read (GET ...)      ✅ (group)      ✅     ✅      (Data_Quality / Data_Catalog group gate)
  run (POST ...)      ✅              ✅     ❌      (require_can_run)
  delete (DELETE ...) ✅              ❌     ❌      (require_admin)
  schedule (PATCH ..) ✅              ❌     ❌      (require_admin)

All three roles keep BOTH features: role decides *capabilities*, the
``Data Platform Services/Data_Quality`` / ``.../Data_Catalog`` group
gates (already open to any member) decide feature visibility.

The identity → role mapping itself (``Principal.app_role``) is unit
tested here too, because it is the highest-risk assumption: it derives
from the realm template's Access Management groups + realm roles
(``platform/charts/infra_services_charts/idp_sso_manager/
realm_teamplate.json``).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.deps import Principal

DQ_GROUP = "Data Platform Services/Data_Quality"
DC_GROUP = "Data Platform Services/Data_Catalog"

# Three principals, all in BOTH feature groups (per product requirement:
# every role has data_catalog + data_quality). Only the Access
# Management role differs.
VIEWER = Principal(
    sub="viewer-sub",
    username="svc-viewer",
    group_paths=[DQ_GROUP, DC_GROUP, "Access Management/Viewers"],
    realm_roles=["Viewer"],
)
USER = Principal(
    sub="user-sub",
    username="svc-user",
    group_paths=[DQ_GROUP, DC_GROUP, "Access Management/Users"],
    realm_roles=["User", "readwrite"],
)
ADMIN = Principal(
    sub="admin-sub",
    username="administrator",
    group_paths=[
        DQ_GROUP,
        DC_GROUP,
        "Access Management/Administrators",
    ],
    realm_roles=["consoleAdmin", "Admin"],
)


# ---------------------------------------------------------------------------
# app_role derivation
# ---------------------------------------------------------------------------


def test_administrator_mapping() -> None:
    assert ADMIN.app_role == "administrators"
    # Realm-role-only admin (tests construct these without groups).
    assert Principal(sub="x", username="x", realm_roles=["admin"]).app_role == "administrators"
    assert Principal(sub="x", username="x", realm_roles=["consoleAdmin"]).app_role == "administrators"


def test_user_mapping() -> None:
    assert USER.app_role == "users"
    # Group-only (no realm role) — Access Management/Users still counts.
    p = Principal(
        sub="x", username="x", group_paths=["Access Management/Users"],
    )
    assert p.app_role == "users"


def test_viewer_mapping() -> None:
    assert VIEWER.app_role == "viewers"
    p = Principal(
        sub="x", username="x", group_paths=["Access Management/Viewers"],
    )
    assert p.app_role == "viewers"


def test_unmapped_principal_falls_back_to_viewer() -> None:
    """Least-privilege default — flagged assumption.

    A principal with feature-group membership but NO Access Management
    group/role maps to ``viewers`` (they could not run anything before
    RBAC either, so nothing regresses).
    """
    p = Principal(sub="x", username="x", group_paths=[DQ_GROUP, DC_GROUP])
    assert p.app_role == "viewers"


# ---------------------------------------------------------------------------
# whoami exposes the role to the SPA
# ---------------------------------------------------------------------------


def test_whoami_exposes_app_role() -> None:
    from app.security.keycloak import get_current_principal
    from app.routers import auth as auth_router

    app = FastAPI()
    app.include_router(auth_router.router)
    app.dependency_overrides[get_current_principal] = lambda: USER

    body = TestClient(app).get("/api/auth/whoami").json()
    assert body["app_role"] == "users"
    assert body["is_admin"] is False


# ---------------------------------------------------------------------------
# Stubs shared by the endpoint tests
# ---------------------------------------------------------------------------


class _StubRegistry:
    """Just enough registry for the f2dq / f2dc routers to call."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def get_project(self, name: str) -> dict[str, Any]:
        return {
            "name": name,
            "path": f"/data/projects/{name}",
            "enabled": True,
            "schedule_enabled": True,
            "cron": "0 6 * * *",
            "last_status": "never",
            "last_run_at": None,
            "last_build_at": None,
            "last_error": None,
            "model_count": 0,
            "column_count": 0,
            "has_erd": False,
            "last_built_size_bytes": 0,
            "alert_count": 0,
            "schema_drift_count": 0,
            "test_count": 0,
        }

    async def list_projects(self) -> list[Any]:
        return []

    async def update_settings(
        self, name: str, *, cron: str | None = None, enabled: bool | None = None,
        table_samples_enabled: bool | None = None,
    ) -> Any:
        self.calls.append(("update_settings", name, cron, enabled))
        return SimpleNamespace(
            name=name,
            table_samples_enabled=True,
            cron=cron or "0 6 * * *",
            schedule_enabled=True if enabled is None else enabled,
            enabled=True,
        )

    async def unenroll(self, name: str, *, purge_reports: bool = True) -> dict[str, Any]:
        self.calls.append(("unenroll", name, purge_reports))
        return {"name": name, "unenrolled": True}


class _StubStatus:
    """Runner/Build status that settles without hitting the warehouse."""

    def __init__(self) -> None:
        self.state = "error"
        self.started_at = None
        self.finished_at = None
        self.error = "stubbed runner failure (authz already decided)"
        self.run_id = None
        self.build_id = None
        self.duration_seconds = 0.0


class _StubRunner:
    def get_status(self, name: str) -> Any:
        s = _StubStatus()
        s.state = "idle"
        return s

    def regenerate(self, name: str, *, trigger: str = "manual", **_kw: Any) -> Any:
        loop = asyncio.get_event_loop()
        fut: Any = loop.create_future()
        loop.call_soon(fut.set_result, _StubStatus())
        return fut


@pytest.fixture
def stub_registry() -> _StubRegistry:
    return _StubRegistry()


def _make_client(
    router_module: Any,
    principal: Principal | None,
    stub_registry: _StubRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    """Inline FastAPI app with the router + principal override (house style)."""
    monkeypatch.setattr(router_module, "get_registry", lambda: stub_registry)
    monkeypatch.setattr(router_module, "get_runner", lambda: _StubRunner())

    async def _no_scheduler(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"state": "noop"}

    # f2dc dropped its scheduler (no catalog schedule anymore); only stub
    # the attribute where the router still has one (f2dq).
    if hasattr(router_module, "reschedule_job"):
        monkeypatch.setattr(router_module, "reschedule_job", _no_scheduler)

    app = FastAPI()
    app.include_router(router_module.router)

    from app.security.keycloak import get_current_principal

    if principal is None:
        def _anon() -> Principal:
            raise HTTPException(status_code=401, detail="Not authenticated")

        app.dependency_overrides[get_current_principal] = _anon
    else:
        app.dependency_overrides[get_current_principal] = lambda: principal
    return TestClient(app)


# ---------------------------------------------------------------------------
# f2dq — run / delete / schedule gates
# ---------------------------------------------------------------------------


@pytest.fixture
def f2dq(
    stub_registry: _StubRegistry, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    import app.routers.f2dq as f2dq_router

    def _make(principal: Principal | None) -> TestClient:
        return _make_client(f2dq_router, principal, stub_registry, monkeypatch)

    yield _make


@pytest.fixture
def f2dc(
    stub_registry: _StubRegistry, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:
    import app.routers.f2dc as f2dc_router

    def _make(principal: Principal | None) -> TestClient:
        return _make_client(f2dc_router, principal, stub_registry, monkeypatch)

    yield _make


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 200), (USER, 200), (ADMIN, 200)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dq_read_open_to_all_three_roles(f2dq, role, expected) -> None:
    r = f2dq(role).get("/api/f2dq/projects")
    assert r.status_code == expected


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 403), (USER, 200), (ADMIN, 200)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dq_run_gate(f2dq, role, expected) -> None:
    """Run now: Administrators + Users only; Viewer is refused server-side."""
    r = f2dq(role).post("/api/f2dq/projects/demo/regenerate")
    assert r.status_code == expected
    if expected == 200:
        assert r.json()["state"] in {"error", "success", "running"}


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 403), (USER, 403), (ADMIN, 200)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dq_delete_gate(f2dq, role, expected) -> None:
    r = f2dq(role).delete("/api/f2dq/projects/demo?purge_reports=true")
    assert r.status_code == expected


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 403), (USER, 403), (ADMIN, 200)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dq_schedule_gate(f2dq, role, expected) -> None:
    r = f2dq(role).patch("/api/f2dq/projects/demo/settings", json={"cron": "0 7 * * *"})
    assert r.status_code == expected


def test_f2dq_legacy_run_gate(f2dq, monkeypatch) -> None:
    """The legacy ``POST /projects/{id}/run`` shim carries the same rule."""
    import app.routers.f2dq as f2dq_router

    assert f2dq(VIEWER).post("/api/f2dq/projects/demo/run").status_code == 403

    # Allowed roles get past the guard; with no DB in tests the project
    # lookup yields nothing → 404, which proves authorization passed.
    class _EmptyResult:
        def scalar_one_or_none(self) -> None:
            return None

    class _EmptySession:
        async def __aenter__(self) -> "_EmptySession":
            return self

        async def __aexit__(self, *_a: Any) -> bool:
            return False

        async def execute(self, _q: Any) -> _EmptyResult:
            return _EmptyResult()

    monkeypatch.setattr(f2dq_router, "SessionLocal", _EmptySession)
    assert f2dq(USER).post("/api/f2dq/projects/demo/run").status_code == 404
    assert f2dq(ADMIN).post("/api/f2dq/projects/demo/run").status_code == 404


def test_f2dq_generate_gate(f2dq, stub_registry, monkeypatch) -> None:
    """``POST /generate`` (in-process engine) — same run capability."""
    import app.routers.f2dq as f2dq_router

    client = f2dq(VIEWER)
    assert client.post("/api/f2dq/projects/demo/generate").status_code == 403

    # For the allowed roles the engine itself must not run in tests —
    # assert the guard passes (404 from the handler, i.e. past authz)
    # by pointing the registry at an unregistered project.
    class _Empty(_StubRegistry):
        async def get_project(self, name: str) -> None:
            return None

    monkeypatch.setattr(f2dq_router, "get_registry", lambda: _Empty())
    assert f2dq(USER).post("/api/f2dq/projects/demo/generate").status_code == 404
    assert f2dq(ADMIN).post("/api/f2dq/projects/demo/generate").status_code == 404


# ---------------------------------------------------------------------------
# f2dc — run / delete / schedule gates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 200), (USER, 200), (ADMIN, 200)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dc_read_open_to_all_three_roles(f2dc, role, expected) -> None:
    r = f2dc(role).get("/api/f2dc/projects")
    assert r.status_code == expected


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 403), (USER, 200), (ADMIN, 200)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dc_run_gate(f2dc, role, expected) -> None:
    r = f2dc(role).post("/api/f2dc/projects/demo/regenerate")
    assert r.status_code == expected


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 403), (USER, 403), (ADMIN, 200)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dc_delete_gate(f2dc, role, expected) -> None:
    r = f2dc(role).delete("/api/f2dc/projects/demo?purge_reports=true")
    assert r.status_code == expected


@pytest.mark.parametrize(
    ("role", "expected"),
    [(VIEWER, 403), (USER, 403), (ADMIN, 410)],
    ids=["viewer", "user", "administrator"],
)
def test_f2dc_schedule_gate(f2dc, role, expected) -> None:
    """f2dc scheduling is retired: the admin gate still applies, admins get 410."""
    r = f2dc(role).patch("/api/f2dc/projects/demo/settings", json={"enabled": False})
    assert r.status_code == expected
    if expected == 410:
        assert "ci" in r.json()["detail"].lower()


def test_anonymous_is_401_everywhere(f2dq, f2dc) -> None:
    assert f2dq(None).get("/api/f2dq/projects").status_code == 401
    assert f2dq(None).post("/api/f2dq/projects/demo/regenerate").status_code == 401
    assert f2dc(None).post("/api/f2dc/projects/demo/regenerate").status_code == 401
