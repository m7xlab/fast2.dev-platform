"""Shared test fixtures."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

# ``test_no_upstream_branding_in_bundled_site`` (and any future
# governance-driven test) imports ``demo.synth`` / ``f2dc_site.builder``
# / ``f2dq_site.builder`` — packages that live in the governance tree.
# The Docker image sets ``PYTHONPATH=/app/governance:/app`` so these
# imports work in the container, but the dev box runs pytest from
# ``services/control_plane`` and the import fails with
# ``ModuleNotFoundError: No module named 'demo'``.
#
# We resolve the governance trees relative to this file and prepend them
# to ``sys.path`` ONCE at conftest import time:
#   * ``services/control_plane/governance`` — the staged tree the
#     Dockerfile COPYs (this is where ``demo`` / ``f2dc_site`` /
#     ``f2dq_site`` live in the dev checkout).
#   * ``services/governance`` — the upstream staging source kept beside
#     the control_plane package (legacy layout).
# Both paths are idempotent — if a higher-level launcher already set
# PYTHONPATH (e.g. CI), the same directories are harmless to add again.
_THIS_FILE = Path(__file__).resolve()
_CONTROL_PLANE_DIR = _THIS_FILE.parent.parent
_GOVERNANCE_DIR = _CONTROL_PLANE_DIR.parent / "governance"
_LOCAL_GOVERNANCE_DIR = _CONTROL_PLANE_DIR / "governance"
for _gov in (_LOCAL_GOVERNANCE_DIR, _GOVERNANCE_DIR):
    if _gov.is_dir() and str(_gov) not in sys.path:
        sys.path.insert(0, str(_gov))

# ``app.config.Settings`` validates required env vars on first import, so
# seed harmless defaults BEFORE any ``app.*`` module is imported.
_TEST_ENV = {
    "APP_ENV": "development",
    "CUSTOMER": "fast2.dev",
    "DB_HOST": "localhost",
    "DB_USER": "control_plane",
    "DB_PASSWORD": "test",
    "DB_NAME": "fast2dev_control_plane",
    "RUN_MIGRATIONS_ON_STARTUP": "false",
    "KEYCLOAK_ISSUER": "http://localhost:8081/realms/fast2dev",
    "KEYCLOAK_REALM": "fast2dev",
    "KEYCLOAK_CLIENT_ID": "control-plane",
    "KEYCLOAK_AUDIENCE": "control-plane",
    "DATA_MODEL_REPO_URL": "https://example.com/data-models.git",
    "GROUP_ACCESS_TOKEN": "test",
    "MINIO_ENDPOINT": "localhost:9000",
    "MINIO_ACCESS_KEY": "test",
    "MINIO_SECRET_KEY": "test",
    "MINIO_BUCKET_NAME": "control-plane",
    "SESSION_SECRET": "test-session-secret",
}
for _k, _v in _TEST_ENV.items():
    os.environ.setdefault(_k, _v)
os.environ.pop("DISABLE_AUTH_FOR_DEV", None)


class FakeSession:
    """Minimal in-memory stand-in for ``AsyncSession`` keyed by primary key.

    Covers exactly the calls the branding router makes (``get`` / ``add``
    / ``delete`` / ``commit``) so endpoint tests don't need Postgres.
    """

    def __init__(self) -> None:
        self.rows: dict[Any, Any] = {}

    async def get(self, _model: type, key: Any, **_kwargs: Any) -> Any:
        return self.rows.get(key)

    def add(self, obj: Any) -> None:
        self.rows[obj.slot] = obj

    async def delete(self, obj: Any) -> None:
        self.rows.pop(obj.slot, None)

    async def commit(self) -> None:
        return None


@pytest.fixture
def fake_db() -> Iterator[FakeSession]:
    yield FakeSession()
