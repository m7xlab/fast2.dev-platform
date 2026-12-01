"""Shared test fixtures."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import fakeredis
import pytest
from fastapi.testclient import TestClient
from redis import Redis

# Force the API to pick up our test environment BEFORE any dbt_api_server
# module is imported. pydantic-settings is read at first access.
os.environ.setdefault("BASIC_AUTH_USER", "airflow")
os.environ.setdefault("BASIC_AUTH_PASSWORD", "s3cr3t")
os.environ.setdefault("DBT_API_GIT_URL", "file:///dev/null")
os.environ.setdefault("DBT_API_PROFILES_DIR", "/tmp/dbtapi-test/runs/profiles")
os.environ.setdefault("DBT_API_PROJECT_DIR", "/tmp/dbtapi-test/dbt_projects")
os.environ.setdefault("DBT_API_REPO_NAME", "jaffle-shop")
os.environ.setdefault("DBT_API_RUN_ROOT", "/tmp/dbtapi-test/runs")
os.environ.setdefault("DBT_API_MANIFEST_PATH", "/tmp/dbtapi-test/artifacts/manifest.msgpack")
os.environ.setdefault("DBT_PROFILES_DIR", "/tmp/dbtapi-test/runs/profiles")


# pydantic-settings caches the result of `get_settings()`. Tests that
# need *unconfigured* settings (e.g. checking defaults) must clear that
# cache or the same Settings() instance keeps coming back with our
# test-env values. `get_settings.cache_clear()` is the standard escape.
from dbt_api_server import config as _config

# Snapshot the env AFTER the setdefault block above so the snapshot
# captures our intended test defaults. Used to restore them after
# tests that used `monkeypatch.delenv` to clear them.
_DEFAULT_TEST_ENV: dict[str, str] = {
    k: v for k, v in os.environ.items() if k.startswith(("BASIC_AUTH_", "DBT_API_", "DBT_"))
}


@pytest.fixture(autouse=True)
def _reset_settings_cache() -> Iterator[None]:
    """Reset settings between tests so monkeypatched env vars take effect.

    Runs BEFORE every test fixture so the API process and the worker
    module both see the test env when they call get_settings() for the
    first time. Without this, the conftest's setdefault lines only run
    at import time and a test that does `monkeypatch.delenv` would leave
    the env empty for the next test.
    """
    # Re-apply our test defaults. Use direct assignment (not setdefault)
    # so a previous test's `monkeypatch.delenv(...)` doesn't take the
    # value with it.
    for k, v in _DEFAULT_TEST_ENV.items():
        os.environ[k] = v
    _config.get_settings.cache_clear()
    yield
    _config.get_settings.cache_clear()


@pytest.fixture(scope="session")
def fake_redis() -> Redis:
    """One fakeredis instance shared across the test session.

    Patches `Redis.from_url` so any module that calls it directly
    (e.g. the Celery task module's `worker_init_handler`) gets the same
    in-memory backend.
    """
    import redis as _redis

    fake = fakeredis.FakeRedis()
    original = _redis.Redis.from_url

    def _patched(url: str, **kw: object) -> Redis:
        # Force decode_responses=False to match production settings.
        return fake

    _redis.Redis.from_url = staticmethod(_patched)  # type: ignore[method-assign]
    yield fake
    _redis.Redis.from_url = original  # type: ignore[method-assign]


@pytest.fixture
def permissive_gate() -> object:
    """A no-op gate for tests that don't care about concurrency limits."""
    gate = type("PermissiveGate", (), {})()
    gate.try_acquire = lambda: True  # type: ignore[attr-defined]
    gate.release = lambda: None  # type: ignore[attr-defined]
    gate.inflight = lambda: 0  # type: ignore[attr-defined]
    gate.ceiling = 999  # type: ignore[attr-defined]
    return gate


@pytest.fixture
def api_client(fake_redis: Redis, permissive_gate: object) -> Iterator[TestClient]:
    """Build the FastAPI app with a fake Redis backend and a permissive gate.

    The test client triggers the lifespan, which loads the manifest from
    disk. If the fixture manifest does not exist yet, build it.
    """
    from dbt_api_server.api.app import create_app
    from dbt_api_server.api.deps import get_gate

    _ensure_manifest_fixture()
    app = create_app()
    app.dependency_overrides[get_gate] = lambda: permissive_gate
    with TestClient(app) as client:
        # Lifespan has run by now and may have overwritten app.state.gate
        # with the real (Lua-using) gate. Replace it with the permissive
        # one so the legacy shim, which reads app.state.gate directly,
        # also sees the bypass.
        app.state.gate = permissive_gate
        yield client


def _ensure_manifest_fixture() -> None:
    """Build a manifest artifact from the bundled jaffle_shop fixture if missing."""
    manifest_path = Path(os.environ["DBT_API_MANIFEST_PATH"])
    if manifest_path.is_file():
        return
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    project = Path(os.environ["DBT_API_PROJECT_DIR"]) / os.environ["DBT_API_REPO_NAME"]
    if not project.is_dir():
        project.parent.mkdir(parents=True, exist_ok=True)
        # The fixture is shipped at tests/e2e/fixtures/jaffle_shop; symlink
        # so a relative path under project dir resolves.
        import tests  # noqa: F401
    from dbt_api_server.dbt.manifest import parse_project, write_artifact

    manifest = parse_project(project)
    write_artifact(manifest, manifest_path)
