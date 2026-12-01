"""Pre-built static-site router tests (``app/routers/sites_built.py``).

We can't easily run a full TestClient here because the CP test harness
plumbs a fake DB; the sites_built router is filesystem-only so we
exercise it with a ``monkeypatch`` over ``BUILT_SITES_ROOT`` plus an
inline FastAPI app (same pattern as ``test_branding.py``).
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
QUALITY_USER = Principal(
    sub="quality-sub",
    username="quality",
    group_paths=["Data Platform Services/Data_Quality"],
)
ANON = None


@pytest.fixture
def built_root(tmp_path, monkeypatch) -> Iterator[Path]:
    """Lay out a fake ``sites_built/f2dc_demo`` + ``f2dq_demo``."""
    f2dc = tmp_path / "f2dc_demo"
    f2dq = tmp_path / "f2dq_demo"
    f2dc.mkdir()
    f2dq.mkdir()
    (f2dc / "index.html").write_text(
        "<html><body>f2dc demo index</body></html>", encoding="utf-8"
    )
    (f2dc / "model").mkdir()
    (f2dc / "model" / "foo.html").write_text(
        "<html><body>f2dc foo model</body></html>", encoding="utf-8"
    )
    (f2dq / "index.html").write_text(
        "<html><body>f2dq demo index</body></html>", encoding="utf-8"
    )
    (f2dq / "alerts.html").write_text(
        "<html><body>f2dq alerts</body></html>", encoding="utf-8"
    )

    import app.routers.sites_built as sb
    monkeypatch.setattr(sb, "BUILT_SITES_ROOT", tmp_path)
    yield tmp_path


@pytest.fixture
def make_client() -> Iterator:
    clients: list[TestClient] = []

    def _make(principal: Principal | None) -> TestClient:
        app = FastAPI()
        import app.routers.sites_built as sb
        app.include_router(sb.f2dc_router)
        app.include_router(sb.f2dq_router)

        # Bypass the RBAC chain by overriding the upstream
        # ``get_current_principal`` dependency — every ``require_group``
        # closure underneath it sees our injected Principal.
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


def test_f2dc_root_serves_index(make_client, built_root):
    c = make_client(CATALOG_USER)
    r = c.get("/f2dc/built/demo")
    assert r.status_code == 200
    assert "f2dc demo index" in r.text


def test_f2dc_path_traversal_rejected(make_client, built_root):
    c = make_client(CATALOG_USER)
    # Attempt to read the dashboard file out of the bundled sites_built dir.
    r = c.get("/f2dc/built/demo/../../etc/passwd")
    # Either 400 (FastAPI path validation) or 404 (our safe-join) — both
    # are correct refusals.
    assert r.status_code in {400, 404}


def test_f2dc_unknown_project_404(make_client, built_root):
    c = make_client(CATALOG_USER)
    r = c.get("/f2dc/built/no-such-project/index.html")
    assert r.status_code == 404


def test_f2dc_known_subfile(make_client, built_root):
    c = make_client(CATALOG_USER)
    r = c.get("/f2dc/built/demo/model/foo.html")
    assert r.status_code == 200
    assert "f2dc foo model" in r.text


def test_f2dq_root_serves_index(make_client, built_root):
    c = make_client(QUALITY_USER)
    r = c.get("/f2dq/built/demo")
    assert r.status_code == 200
    assert "f2dq demo index" in r.text


def test_f2dq_known_subfile(make_client, built_root):
    c = make_client(QUALITY_USER)
    r = c.get("/f2dq/built/demo/alerts.html")
    assert r.status_code == 200
    assert "f2dq alerts" in r.text


def test_anonymous_blocked(make_client, built_root):
    c = make_client(ANON)
    r = c.get("/f2dc/built/demo/index.html")
    assert r.status_code in {401, 403}


def test_quality_user_blocked_from_f2dc(make_client, built_root):
    c = make_client(QUALITY_USER)
    r = c.get("/f2dc/built/demo/index.html")
    # Quality user has no catalog group → 403.
    assert r.status_code == 403


def test_no_upstream_branding_in_bundled_site(tmp_path):
    """Sanity: the bundled demo site must not contain upstream strings.

    This guards against a regression where an upstream library starts
    leaking into our pipeline and we don't notice.
    """
    from app.f2dc_engine.generate import generate as f2dc_generate
    from demo.synth import write_demo
    from f2dq_site.builder import build as f2dq_build

    proj, _ = write_demo(tmp_path)
    f2dc = Path(tmp_path) / "f2dc_demo"
    f2dq = Path(tmp_path) / "f2dq_demo"
    result = f2dc_generate(proj, out_dir=f2dc)
    assert result.ok, result.error
    f2dq_build(proj, out_dir=f2dq)
    banned = ("dbt docs", "dbt-docs", "dbdocs",
               "segment.io", "powered by", "getdbt.com")
    # f2dc is JSON payload + REST tree now (no HTML) — scan every text file.
    for f in f2dc.rglob("*"):
        if f.is_file():
            txt = f.read_bytes().decode("utf-8", errors="ignore").lower()
            for bad in banned:
                assert bad not in txt, f"f2dc leaked {bad!r} in {f.name}"
    for html in f2dq.rglob("*.html"):
        txt = html.read_text(encoding="utf-8").lower()
        for bad in banned:
            assert bad not in txt, f"f2dq leaked {bad!r} in {html.name}"