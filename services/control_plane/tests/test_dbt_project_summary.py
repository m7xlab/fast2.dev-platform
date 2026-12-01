"""JSON aggregate GET /api/dbt/projects/{name}.

The router (``app.routers.dbt_project_summary``) reads from the f2dc +
f2dq registries in-process — no dbt / dbdocs invocation. We exercise
the same path the SPA would, with the RBAC chain mocked out via
inline FastAPI + ``dependency_overrides`` (same pattern as
``test_sites_built.py``).

Coverage:
* unauthenticated → 401
* unknown project → 404
* project registered in f2dc only → 200 with full JSON shape
* project registered in f2dq only → 200 with full JSON shape
"""
from __future__ import annotations

from typing import Any, Iterator

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

# --- registry stubs ------------------------------------------------------
# The router calls ``await get_catalog_registry().get_project(name)`` and
# ``await get_quality_registry().get_project(name)``. We patch those
# with monkeypatch so the test stays unit-level (no Postgres, no
# ``app.db`` import).


from app.deps import Principal  # noqa: E402

CATALOG_USER = Principal(
    sub="dbt-summary-sub",
    username="dbt-summary",
    group_paths=["Data Platform Services/Data_Project_Management"],
)
ANON = None


class _StubCatalogSummary:
    """Minimal duck-type of ``CatalogSummary.to_dict()``."""

    def __init__(self, name: str, **kwargs: Any) -> None:
        self.name = name
        self._extra = kwargs

    def to_dict(self) -> dict[str, Any]:
        base = {
            "name": self.name,
            "path": f"/data/projects/{self.name}",
            "last_build_at": None,
            "last_status": "ok",
            "last_error": None,
            "enabled": True,
            "cron": "0 5 * * *",
            "model_count": 7,
            "column_count": 42,
            "has_erd": True,
            "last_built_size_bytes": 0,
        }
        base.update(self._extra)
        return base


class _StubQualitySummary:
    def __init__(self, name: str, **kwargs: Any) -> None:
        self.name = name
        self._extra = kwargs

    def to_dict(self) -> dict[str, Any]:
        base = {
            "name": self.name,
            "path": f"/data/projects/{self.name}",
            "last_run_at": None,
            "last_status": "ok",
            "alert_count": 0,
            "schema_drift_count": 0,
            "test_count": 12,
        }
        base.update(self._extra)
        return base


@pytest.fixture
def patch_registries(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Patch the catalog + quality registries so the test is hermetic."""

    class _StubRegistry:
        def __init__(self, projects: dict[str, Any]) -> None:
            self._projects = projects

        async def get_project(self, name: str) -> Any:
            return self._projects.get(name)

    catalog = _StubRegistry(
        {
            "carbid_faker_sales": _StubCatalogSummary(
                "carbid_faker_sales",
                model_count=7,
                column_count=42,
                has_erd=True,
            ),
        }
    )
    quality = _StubRegistry(
        {
            "carbid_faker_sales": _StubQualitySummary("carbid_faker_sales"),
            "f2dq_only_project": _StubQualitySummary(
                "f2dq_only_project",
                alert_count=3,
                schema_drift_count=1,
                test_count=12,
            ),
        }
    )

    import app.services.catalog.registry as cat_reg
    import app.services.quality.registry as qual_reg

    monkeypatch.setattr(cat_reg, "get_registry", lambda: catalog)
    monkeypatch.setattr(qual_reg, "get_registry", lambda: quality)
    # The router binds ``get_registry`` into its OWN namespace at import    # time (``from ... import get_registry as ...``). Patching the registry    # modules alone is only enough when the router module happens to be
    # first imported while these patches are active; when an earlier test
    # already imported the router (e.g. via ``app.main``), the router's
    # bound names must be patched directly. Do both so the fixture is
    # order-independent.
    import app.routers.dbt_project_summary as dbt_sum

    monkeypatch.setattr(dbt_sum, "get_catalog_registry", lambda: catalog)
    monkeypatch.setattr(dbt_sum, "get_quality_registry", lambda: quality)
    yield


@pytest.fixture
def make_client(patch_registries: None) -> Iterator:
    """Factory mirroring the pattern in ``test_sites_built.py``."""
    clients: list[TestClient] = []

    def _make(principal: Principal | None) -> TestClient:
        app = FastAPI()
        import app.routers.dbt_project_summary as dbt_sum
        app.include_router(dbt_sum.router)

        from app.security.keycloak import get_current_principal

        if principal is None:
            def _anon() -> Principal:
                raise HTTPException(status_code=401, detail="Not authenticated")
            app.dependency_overrides[get_current_principal] = _anon
        else:
            app.dependency_overrides[get_current_principal] = lambda: principal

        c = TestClient(app)
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.close()


# ---------------------------------------------------------------------------
# 1. Unknown project → 404 (when not in either registry)
# ---------------------------------------------------------------------------


def test_unknown_project_returns_404(make_client) -> None:
    c = make_client(CATALOG_USER)
    resp = c.get("/api/dbt/projects/no_such_project")
    assert resp.status_code == 404
    assert "not registered" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# 2. Unauthenticated → 401
# ---------------------------------------------------------------------------


def test_unauthenticated_returns_401(make_client) -> None:
    c = make_client(ANON)
    resp = c.get("/api/dbt/projects/carbid_faker_sales")
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Not authenticated"}


# ---------------------------------------------------------------------------
# 3. Known project (catalog-only registration) → 200 + full JSON shape
# ---------------------------------------------------------------------------


def test_known_project_returns_200_with_full_shape(make_client) -> None:
    c = make_client(CATALOG_USER)
    resp = c.get("/api/dbt/projects/carbid_faker_sales")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # Identity
    assert body["name"] == "carbid_faker_sales"
    assert body["path"] == "/data/projects/carbid_faker_sales"

    # Three-layer aggregation
    assert "catalog" in body and body["catalog"]["name"] == "carbid_faker_sales"
    assert "quality" in body
    assert "compile" in body
    assert "engines" in body

    # Catalog side carries the counts the HTML console also surfaces.
    cat = body["catalog"]
    assert cat["model_count"] == 7
    assert cat["column_count"] == 42
    assert cat["has_erd"] is True

    # Quality side is present (it's the dict we patched in).
    assert isinstance(body["quality"], dict)
    assert body["quality"]["name"] == "carbid_faker_sales"

    # Engines block carries at least the engine name + cache status
    # (cache is {} when the f2dq_cache module is unavailable in tests —
    # the helper falls back to {} on ImportError, never to a 500).
    assert body["engines"]["engine"] == "fast2dev_dbt_engine"
    assert isinstance(body["engines"]["cache"], dict)

    # Helpful link keys.
    links = body["links"]
    assert links["html_console"] == "/dbt/projects/carbid_faker_sales"
    assert links["compile"] == "/api/dbt/projects/carbid_faker_sales/compile"
    assert links["f2dc_files"] == "/api/f2dc/projects/carbid_faker_sales/files/index.html"
    assert links["f2dq_view"] == "/api/f2dq/projects/carbid_faker_sales/view"

    # ``manifest_loaded`` is a boolean (False here — no fixture target/).
    assert isinstance(body["manifest_loaded"], bool)


def test_f2dq_only_project_returns_200(make_client) -> None:
    """Project registered only in f2dq (no f2dc entry) still works."""
    resp = make_client(CATALOG_USER).get("/api/dbt/projects/f2dq_only_project")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["name"] == "f2dq_only_project"
    assert body["catalog"] is None  # not in the catalog stub
    assert body["quality"]["alert_count"] == 3
    assert body["quality"]["schema_drift_count"] == 1


# ---------------------------------------------------------------------------
# 4. RBAC — wrong group → 403
# ---------------------------------------------------------------------------


def test_wrong_group_returns_403() -> None:
    """A user with the WRONG group (not the management one) is rejected.

    The ``require_group`` dependency is captured at route-registration
    time so we exercise the real path: build a client whose principal
    has a different group and confirm 403 lands BEFORE the handler
    body runs (404 is therefore not observed — authz gates first).
    """
    wrong_group_user = Principal(
        sub="wrong-group-sub",
        username="engineer",
        group_paths=["Data Platform Services/Data_Catalog"],   # NOT management
    )

    # Build an inline app with the same RBAC overrides as make_client.
    app = FastAPI()
    import app.routers.dbt_project_summary as dbt_sum
    app.include_router(dbt_sum.router)
    from app.security.keycloak import get_current_principal
    app.dependency_overrides[get_current_principal] = lambda: wrong_group_user

    c = TestClient(app, raise_server_exceptions=False)
    resp = c.get("/api/dbt/projects/carbid_faker_sales")
    assert resp.status_code == 403
    assert "group required" in resp.json()["detail"]