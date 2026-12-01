"""Shared fixtures for integration tests."""

from __future__ import annotations

import os

import pytest


# Test-environment defaults. Mirror the root conftest; explicit here so
# `eager_celery` works even when the autouse `_reset_settings_cache` from
# the root conftest has not yet run (pytest fixture ordering is subtle).
_TEST_ENV: dict[str, str] = {
    "BASIC_AUTH_USER": "airflow",
    "BASIC_AUTH_PASSWORD": "s3cr3t",
    "DBT_API_GIT_URL": "file:///dev/null",
    "DBT_API_PROFILES_DIR": "/tmp/dbtapi-test/runs/profiles",
    "DBT_API_PROJECT_DIR": "/tmp/dbtapi-test/dbt_projects",
    "DBT_API_REPO_NAME": "jaffle-shop",
    "DBT_API_RUN_ROOT": "/tmp/dbtapi-test/runs",
    "DBT_API_MANIFEST_PATH": "/tmp/dbtapi-test/artifacts/manifest.msgpack",
    "DBT_PROFILES_DIR": "/tmp/dbtapi-test/runs/profiles",
}


@pytest.fixture
def eager_celery(api_client) -> None:
    """Configure Celery to run tasks in-process for the duration of one test.

    Smoke-test-only: production runs dbt on real workers connected to Valkey.
    The Lua-based ConcurrencyGate also requires real Valkey; this
    fixture installs a permissive gate in BOTH the API's app.state
    and the task module's global so the dispatch path is bypassed.

    Depends on `api_client` so the FastAPI lifespan (which sets up app
    state) has run. Re-applies test env, clears the settings cache, and
    re-runs `worker_init_handler` so the worker's cached `_settings`
    global matches the current env.
    """
    # Re-apply test env AFTER any monkeypatching earlier in the test.
    for k, v in _TEST_ENV.items():
        os.environ[k] = v
    from dbt_api_server import config as _config
    _config.get_settings.cache_clear()

    from dbt_api_server.execution.tasks import app as celery_app, worker_init_handler
    import dbt_api_server.execution.tasks as tmod

    # Clear the worker's cached globals so the next call to
    # worker_init_handler re-reads env.
    tmod._settings = None
    tmod._state = None
    tmod._gate = None
    tmod._idem = None
    tmod._warm_manifest = None

    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    # Manually fire the worker_init signal handler so the in-process
    # worker has its globals (settings, state, gate, idem, manifest).
    worker_init_handler()

    # The gate that worker_init built uses Lua scripts (EVALSHA) which
    # fakeredis doesn't implement. Replace it with a permissive stub.
    class _PermissiveGate:
        def try_acquire(self): return True
        def release(self): pass
        def inflight(self): return 0
        @property
        def ceiling(self): return 999

    tmod._gate = _PermissiveGate()

    yield
    # Reset so other tests don't get stuck in eager mode.
    celery_app.conf.task_always_eager = False
    celery_app.conf.task_eager_propagates = False
