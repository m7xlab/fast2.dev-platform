"""CI machine-auth sync endpoint."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import ci
from app.security.keycloak import require_ci_client


def _app(monkeypatch, tmp_path: Path, *, after=None, override_auth: bool = True) -> TestClient:
    from app.services import ci_sync

    dest = tmp_path / "projects" / "ivdrive"
    dest.mkdir(parents=True)
    (dest / "dbt_project.yml").write_text("name: ivdrive\n")

    async def fake_after(name, revision, branch, path):
        return {
            "name": name,
            "revision": revision,
            "branch": branch,
            "path": str(path),
            "catalog": {"added": 1},
            "quality": {"added": 1},
            "state": "accepted",
            "compile_ok": True,
            "namespace": "f2dq",
            "regen": "async",
        }

    monkeypatch.setattr(ci_sync, "materialize_project", lambda name, revision: dest)
    monkeypatch.setattr(ci_sync, "after_materialize", after or fake_after)

    app = FastAPI()
    if override_auth:
        app.dependency_overrides[require_ci_client] = lambda: {"azp": "fast2dev-cicd"}
    app.include_router(ci.router)
    return TestClient(app)


def test_sync_accepts_valid_project(monkeypatch, tmp_path):
    client = _app(monkeypatch, tmp_path)
    resp = client.post("/api/ci/projects/ivdrive/sync", json={"revision": "abc123", "branch": "main"})
    assert resp.status_code == 202
    body = resp.json()
    assert body["state"] == "accepted"
    assert body["name"] == "ivdrive"
    assert body["revision"] == "abc123"
    assert body["compile_ok"] is True


def test_sync_rejects_path_traversal(monkeypatch, tmp_path):
    client = _app(monkeypatch, tmp_path)
    resp = client.post("/api/ci/projects/_nope/sync", json={"revision": "abc"})
    assert resp.status_code == 400


def test_sync_returns_500_when_compile_fails(monkeypatch, tmp_path):
    async def boom(name, revision, branch, path):
        raise RuntimeError("dbt compile failed for ivdrive: deps exploded")

    client = _app(monkeypatch, tmp_path, after=boom)
    resp = client.post("/api/ci/projects/ivdrive/sync", json={"revision": "abc123"})
    assert resp.status_code == 500
    assert "compile failed" in resp.json()["detail"]


def test_after_materialize_raises_on_compile_failure(monkeypatch, tmp_path):
    import asyncio
    import importlib

    from app.services import ci_sync

    dest = tmp_path / "proj"
    dest.mkdir()
    (dest / "dbt_project.yml").write_text("name: proj\n")

    class _Reg:
        async def sync_with_filesystem(self):
            return {"added": 0}

    class _Runner:
        def regenerate(self, *a, **k):
            raise AssertionError("regen must not start after compile failure")

    monkeypatch.setattr(ci_sync, "get_catalog_registry", lambda: _Reg())
    monkeypatch.setattr(ci_sync, "get_quality_registry", lambda: _Reg())
    monkeypatch.setattr(ci_sync, "get_catalog_runner", lambda: _Runner())
    monkeypatch.setattr(ci_sync, "get_quality_runner", lambda: _Runner())
    monkeypatch.setattr(ci_sync, "is_data_quality_enrolled", lambda path: False)
    # ``app.dbt_engine.compile`` is also a re-exported function — patch the module.
    compile_mod = importlib.import_module("app.dbt_engine.compile")
    monkeypatch.setattr(
        compile_mod,
        "compile",
        lambda *a, **k: SimpleNamespace(ok=False, error="parse failed"),
    )

    with pytest.raises(RuntimeError, match="dbt compile failed"):
        asyncio.run(ci_sync.after_materialize("proj", "rev", "main", dest))



def test_valid_project_name():
    from app.services.ci_sync import valid_project_name

    assert valid_project_name("ivdrive")
    assert valid_project_name("a")
    assert not valid_project_name("../x")
    assert not valid_project_name("has space")
    assert not valid_project_name("")


# --- machine credential enforcement -----------------------------------------


def test_sync_rejects_unauthenticated_caller(monkeypatch, tmp_path):
    """No token -> 401. ``bypass_enabled()`` is False in tests (conftest
    pops DISABLE_AUTH_FOR_DEV), so the real ``require_ci_client`` runs."""
    client = _app(monkeypatch, tmp_path, override_auth=False)
    resp = client.post(
        "/api/ci/projects/ivdrive/sync", json={"revision": "abc123"}
    )
    assert resp.status_code == 401


def test_sync_rejects_non_ci_client_token(monkeypatch, tmp_path):
    """A token minted for a different client (azp != fast2dev-cicd) -> 403."""
    import app.security.keycloak as keycloak

    seen = {}

    async def fake_decode(_token, check_audience=True):
        seen["check_audience"] = check_audience
        return {"azp": "some-other-client"}

    monkeypatch.setattr(keycloak, "_decode_token", fake_decode)
    client = _app(monkeypatch, tmp_path, override_auth=False)
    resp = client.post(
        "/api/ci/projects/ivdrive/sync",
        json={"revision": "abc123"},
        headers={"Authorization": "Bearer not-the-ci-client"},
    )
    assert resp.status_code == 403
    assert seen["check_audience"] is False


def test_sync_404_when_project_absent_from_repo(monkeypatch, tmp_path):
    """Push that names no materialisable project: FileNotFoundError -> 404.

    The pipeline never calls sync for a repo with no detected dbt project
    (checkout outputs ``[]`` -> zero project tasks), so this is the
    endpoint-level guard, not the normal no-op path.
    """
    from app.services import ci_sync

    def missing(name, revision):
        raise FileNotFoundError(f"no dbt project {name!r} at revision {revision}")

    client = _app(monkeypatch, tmp_path)
    monkeypatch.setattr(ci_sync, "materialize_project", missing)
    resp = client.post(
        "/api/ci/projects/ghost/sync", json={"revision": "abc123"}
    )
    assert resp.status_code == 404


def _run_after_materialize(monkeypatch, tmp_path, enrolled):
    """The CI path records trigger='ci' on BOTH the f2dc and f2dq runners.

    The runners coalesce per project, so a push burst piggy-backs onto one
    run; ``enabled`` (schedule) is never consulted here — a CI sync is an
    explicit run even when the project's cron is disabled.
    """
    import asyncio
    import importlib

    from app.services import ci_sync

    dest = tmp_path / "proj"
    dest.mkdir()
    (dest / "dbt_project.yml").write_text("name: proj\n")

    class _Reg:
        async def sync_with_filesystem(self):
            return {"added": 0}

    class _Runner:
        def __init__(self):
            self.calls = []

        def regenerate(self, name, *, trigger="manual", **_kw):
            self.calls.append((name, trigger))

    catalog_runner = _Runner()
    quality_runner = _Runner()

    monkeypatch.setattr(ci_sync, "get_catalog_registry", lambda: _Reg())
    monkeypatch.setattr(ci_sync, "get_quality_registry", lambda: _Reg())
    monkeypatch.setattr(ci_sync, "get_catalog_runner", lambda: catalog_runner)
    monkeypatch.setattr(ci_sync, "get_quality_runner", lambda: quality_runner)
    monkeypatch.setattr(ci_sync, "is_data_quality_enrolled", lambda path: enrolled)
    import app.f2dq_engine.utils as f2dq_utils
    monkeypatch.setattr(f2dq_utils, "detect_namespace", lambda path: "f2dq")
    compile_mod = importlib.import_module("app.dbt_engine.compile")
    monkeypatch.setattr(
        compile_mod,
        "compile",
        lambda *a, **k: SimpleNamespace(ok=True, error=None),
    )

    payload = asyncio.run(ci_sync.after_materialize("proj", "rev", "main", dest))
    assert payload["state"] == "accepted"
    return catalog_runner.calls, quality_runner.calls


def test_after_materialize_triggers_ci_regen_for_both_projects(monkeypatch, tmp_path):
    catalog, quality = _run_after_materialize(monkeypatch, tmp_path, enrolled=True)
    assert catalog == [("proj", "ci")]
    assert quality == [("proj", "ci")]


def test_after_materialize_skips_quality_when_not_enrolled(monkeypatch, tmp_path):
    catalog, quality = _run_after_materialize(monkeypatch, tmp_path, enrolled=False)
    assert catalog == [("proj", "ci")]
    assert quality == []
