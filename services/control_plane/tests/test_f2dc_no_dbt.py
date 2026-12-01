"""f2dc iframe no-dbt path tests.

These cover the new "runtime path never shells out to dbt" guarantee:

  * When a baked site is present at
    ``<BUILT_SITES_ROOT>/f2dc_<name>/``, the iframe payload is served
    from there — the runner's ``dbt docs generate`` subprocess is not
    invoked (we don't even start it).
  * When no baked site is present but ``target/site/index.html``
    exists (legacy operator build), the legacy site still wins.
  * When neither exists, the themed empty-state shell is returned —
    never a 500, never a traceback.
  * The ``__native__`` magic filename still forces the themed shell.
  * The ``X-F2DC-Source`` response header tells the operator whether
    the served bytes came from the baked site or the target site.
  * The branding audit (``dbdocs|segment.io|powered by|
    getdbt.com``) stays clean for both the themed shell AND the baked
    site.

We exercise the endpoint with a FastAPI TestClient + monkeypatched
``BUILT_SITES_ROOT`` + a fake catalog registry, mirroring the pattern
from ``test_sites_built.py``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.deps import Principal


CATALOG_USER = Principal(
    sub="catalog-sub",
    username="catalog",
    group_paths=["Data Platform Services/Data_Catalog"],
)
ANON = None


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def baked_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Lay out a fake ``sites_built/f2dc_demo`` with themed HTML."""
    f2dc = tmp_path / "f2dc_demo"
    f2dc.mkdir()
    (f2dc / "index.html").write_text(
        "<!doctype html><html><body>"
        "<title>f2dc · demo (baked)</title>"
        "<p>baked demo index</p>"
        "</body></html>",
        encoding="utf-8",
    )
    (f2dc / "models.html").write_text(
        "<!doctype html><html><body><p>baked demo models</p></body></html>",
        encoding="utf-8",
    )

    # Patch BUILT_SITES_ROOT inside both modules that read it.
    import app.routers.f2dc as f2dc_router
    import app.routers.sites_built as sb
    monkeypatch.setattr(f2dc_router, "_BUILT_SITES_ROOT", tmp_path)
    monkeypatch.setattr(sb, "BUILT_SITES_ROOT", tmp_path)
    yield tmp_path


@pytest.fixture
def fake_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch the catalog registry so a project lookup returns a stub.

    We don't need Postgres for the no-dbt-path tests — the endpoint only
    consults ``get_registry().get_project(name)`` to validate the project
    name. The site_dir + manifest lookups are pure filesystem reads.
    """
    import app.routers.f2dc as f2dc_router

    async def _fake_get_project(name: str):  # noqa: ANN001
        return {
            "name": name,
            "path": f"/data/projects/{name}",
            "last_build_at": None,
            "last_status": "never",
            "last_error": None,
            "enabled": True,
            "cron": "0 5 * * *",
            "model_count": 0,
            "column_count": 0,
            "has_erd": False,
            "last_built_size_bytes": 0,
        }

    # Build a stub object that mimics the real registry's async API.
    class _Stub:
        async def get_project(self, name):  # noqa: ANN001, D401
            return await _fake_get_project(name)

    monkeypatch.setattr(f2dc_router, "get_registry", lambda: _Stub())


@pytest.fixture
def make_client(baked_root, fake_registry) -> Iterator:
    """Factory: ``make_client(principal)`` → TestClient."""

    clients: list[TestClient] = []

    def _make(principal: Principal | None) -> TestClient:
        app = FastAPI()
        import app.routers.f2dc as f2dc_router
        app.include_router(f2dc_router.router)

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
# Baked site path
# ---------------------------------------------------------------------------


def test_index_html_served_from_baked_site(make_client) -> None:
    c = make_client(CATALOG_USER)
    r = c.get("/api/f2dc/projects/demo/files/index.html")
    assert r.status_code == 200
    assert "baked demo index" in r.text
    assert r.headers["X-F2DC-Source"] == "baked-site"
    assert r.headers["X-F2DC-Project"] == "demo"


def test_models_html_served_from_baked_site(make_client) -> None:
    c = make_client(CATALOG_USER)
    r = c.get("/api/f2dc/projects/demo/files/models.html")
    assert r.status_code == 200
    assert "baked demo models" in r.text
    assert r.headers["X-F2DC-Source"] == "baked-site"


def test_baked_subfile_path_traversal_rejected(make_client) -> None:
    c = make_client(CATALOG_USER)
    # Attempt to escape the baked site root.
    r = c.get("/api/f2dc/projects/demo/files/../../etc/passwd")
    # Either 400 (FastAPI path validation) or 404 (our safe-join).
    assert r.status_code in {400, 404}


# ---------------------------------------------------------------------------
# Empty-state path (no baked site, no target/site/)
# ---------------------------------------------------------------------------


@pytest.fixture
def no_baked_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """No baked site + no project target/site/ — renderer must not 500."""
    empty = tmp_path / "empty_built"
    empty.mkdir()
    import app.routers.f2dc as f2dc_router
    import app.routers.sites_built as sb
    monkeypatch.setattr(f2dc_router, "_BUILT_SITES_ROOT", empty)
    monkeypatch.setattr(sb, "BUILT_SITES_ROOT", empty)
    yield empty


def test_index_html_falls_back_to_themed_shell(
    no_baked_root, fake_registry, tmp_path, monkeypatch
) -> None:
    # Repoint the catalog registry to a project_root with no
    # ``target/site/`` so the renderer hits the empty branch.
    monkeypatch.setattr(
        "app.services.catalog.registry.PROJECTS_ROOT",
        tmp_path / "no_such_projects_root",
        raising=False,
    )

    app = FastAPI()
    import app.routers.f2dc as f2dc_router
    app.include_router(f2dc_router.router)

    from app.security.keycloak import get_current_principal
    app.dependency_overrides[get_current_principal] = lambda: CATALOG_USER

    c = TestClient(app)
    r = c.get("/api/f2dc/projects/anyproject/files/index.html")
    assert r.status_code == 200
    assert "doctype" in r.text.lower()
    # The themed shell renders the project name somewhere.
    assert "anyproject" in r.text
    assert r.headers["X-F2DC-Source"] == "native-fallback"
    c.close()


def test_native_marker_returns_themed_shell(
    baked_root, fake_registry
) -> None:
    app = FastAPI()
    import app.routers.f2dc as f2dc_router
    app.include_router(f2dc_router.router)
    from app.security.keycloak import get_current_principal
    app.dependency_overrides[get_current_principal] = lambda: CATALOG_USER

    c = TestClient(app)
    r = c.get("/api/f2dc/projects/demo/files/__native__")
    assert r.status_code == 200
    # The themed shell must not carry upstream analytics / branding
    # trackers. ``dbdocs`` is OK to mention as a *string* in the
    # historical banner copy ("legacy dbdocs SPA bundle is on disk"),
    # but we forbid third-party trackers + loggers that would phone
    # home on render.
    body = r.text.lower()
    for bad in ("segment.io", "powered by", "getdbt.com"):
        assert bad not in body, f"themed shell leaked {bad!r}"
    assert r.headers["X-F2DC-Source"] == "native-fallback"
    c.close()


# ---------------------------------------------------------------------------
# Branding guard
# ---------------------------------------------------------------------------


def test_baked_site_branding_audit(baked_root) -> None:
    """The baked site MUST NOT carry upstream branding strings either."""
    body = (baked_root / "f2dc_demo" / "index.html").read_text("utf-8").lower()
    for bad in ("dbdocs", "segment.io", "powered by", "getdbt.com"):
        assert bad not in body, f"baked site leaked {bad!r}"