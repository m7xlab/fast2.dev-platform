"""f2dq cache endpoint contract tests.

The cache observability surface:
  * ``GET  /api/f2dq/cache/stats``            — hit/miss/error counters + hit_ratio
  * ``POST /api/f2dq/cache/invalidate/{name}`` — operator escape hatch to drop L1+L2

The ``/alerts`` endpoint contract:
  * Goes through the read-through cache (the historical disk-walk
    implementation was the slow path the SPA was hitting on every
    poll). The endpoint still returns the same shape, but ``get_alerts``
    now reuses the per-project L1+L2 cache.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException, Response

from app.f2dq_engine.cache import F2dqCache, reset_cache


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_cache(monkeypatch):
    """A cache that pretends Valkey is reachable but reports 0/0/0 stats."""
    cache = F2dqCache(url="redis://fake-local:6379/0")
    cache._ever_ok = True
    cache._last_status = "ok"
    cache.stats.hits = 17
    cache.stats.misses = 3
    cache.stats.errors = 1
    cache.stats.invalidations = 2
    cache._l1["f2dq:v1:demo:overview"] = {"warm": True}
    # Stub out ping so the live-PING call in /cache/stats doesn't
    # bump our pre-set error counter (the test environment has no
    # Redis running, and we don't want to test the L2 connection
    # here — only the hit-ratio math).
    cache.ping = lambda: True
    monkeypatch.setattr(
        "app.routers.f2dq._get_cache", lambda: cache
    )
    reset_cache()
    yield cache
    reset_cache()


# ---------------------------------------------------------------------------
# /cache/stats
# ---------------------------------------------------------------------------


def test_cache_stats_returns_hit_ratio(fake_cache):
    from app.routers.f2dq import cache_stats

    async def _principal_stub():
        return MagicMock()

    # Patch the dep to bypass RBAC.
    with patch("app.routers.f2dq.require_group", return_value=_principal_stub):
        import asyncio
        result = asyncio.run(cache_stats())
    assert result["hits"] == 17
    assert result["misses"] == 3
    assert result["errors"] == 1
    assert result["invalidations"] == 2
    # hit_ratio = 17 / (17 + 3) = 0.85
    assert abs(result["hit_ratio"] - 0.85) < 1e-9
    assert "hint" in result
    assert result["ever_ok"] is True


def test_cache_stats_handles_no_traffic(monkeypatch):
    """Fresh pod: hits=misses=0 → hit_ratio is None, not a ZeroDivisionError."""
    cache = F2dqCache(url="redis://fake-local:6379/0")
    cache._ever_ok = True
    cache._last_status = "ok"
    monkeypatch.setattr("app.routers.f2dq._get_cache", lambda: cache)
    reset_cache()
    try:
        from app.routers.f2dq import cache_stats

        async def _p():
            return MagicMock()

        with patch("app.routers.f2dq.require_group", return_value=_p):
            import asyncio
            result = asyncio.run(cache_stats())
        assert result["hits"] == 0
        assert result["misses"] == 0
        assert result["hit_ratio"] is None
    finally:
        reset_cache()


# ---------------------------------------------------------------------------
# /cache/invalidate/{name}
# ---------------------------------------------------------------------------


def test_cache_invalidate_returns_key_count(fake_cache):
    from app.routers.f2dq import cache_invalidate_project

    fake_cache.invalidate_project = MagicMock(return_value=4)

    async def _p():
        return MagicMock()

    with patch("app.routers.f2dq.require_group", return_value=_p):
        import asyncio
        result = asyncio.run(cache_invalidate_project("carbid_faker_sales"))
    assert result["ok"] is True
    assert result["project"] == "carbid_faker_sales"
    assert result["l2_keys_deleted"] == 4
    fake_cache.invalidate_project.assert_called_once_with("carbid_faker_sales")


# ---------------------------------------------------------------------------
# /alerts goes through the cache
# ---------------------------------------------------------------------------


def _principal():
    return MagicMock()


def test_alerts_uses_cache_for_each_project(monkeypatch):
    """``get_alerts`` must NOT walk the disk for every project.

    It should call ``_cached_report_payload`` (or equivalent) once per
    project and pass ``warmup=True`` so cold reads still populate the
    L1 — without that, the cache is empty on the very first poll and
    every SPA render re-walks disk.
    """
    # Three projects, each with its own alerts.json
    fake_summaries = [
        MagicMock(),
        MagicMock(),
        MagicMock(),
    ]
    fake_summaries[0].name = "proj-a"
    fake_summaries[1].name = "proj-b"
    fake_summaries[2].name = "proj-c"

    call_count = {"n": 0}

    def fake_cached(name, filename, *, warmup=False):
        call_count["n"] += 1
        return {"schema_drift": [{"table": f"{name}.t"}]}

    async def fake_list_projects():
        return fake_summaries

    monkeypatch.setattr(
        "app.routers.f2dq._cached_report_payload", fake_cached
    )
    monkeypatch.setattr(
        "app.routers.f2dq.get_registry",
        lambda: MagicMock(list_projects=fake_list_projects),
    )

    from app.routers.f2dq import get_alerts

    with patch("app.routers.f2dq.require_group", return_value=_principal):
        import asyncio
        result = asyncio.run(get_alerts(Response()))

    # One call per project — not zero (would mean disk walk), not
    # many-per-project (would mean cache thrash).
    assert call_count["n"] == 3
    # Flatten shape: 3 projects × 1 alert type × 1 item = 3 entries,
    # each with a ``project`` field.
    assert len(result) == 3
    for entry in result:
        assert entry["project"] in {"proj-a", "proj-b", "proj-c"}
        assert entry["type"] == "schema_drift"


def test_alerts_skips_projects_without_alerts_json(monkeypatch):
    """A project whose ``alerts.json`` is missing must be silently skipped."""
    fake_summaries = [MagicMock(), MagicMock()]
    fake_summaries[0].name = "has-alerts"
    fake_summaries[1].name = "no-alerts"

    def fake_cached(name, filename, *, warmup=False):
        if name == "no-alerts":
            raise HTTPException(status_code=404, detail="missing")
        return {"schema_drift": [{"table": f"{name}.t"}]}

    async def fake_list_projects():
        return fake_summaries

    monkeypatch.setattr(
        "app.routers.f2dq._cached_report_payload", fake_cached
    )
    monkeypatch.setattr(
        "app.routers.f2dq.get_registry",
        lambda: MagicMock(list_projects=fake_list_projects),
    )

    from app.routers.f2dq import get_alerts

    with patch("app.routers.f2dq.require_group", return_value=_principal):
        import asyncio
        result = asyncio.run(get_alerts(Response()))

    # Only the project that had alerts.json contributes.
    assert len(result) == 1
    assert result[0]["project"] == "has-alerts"
