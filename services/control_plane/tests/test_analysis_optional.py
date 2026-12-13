"""Installs without a BI tool: Data Analysis is hidden everywhere in the console."""
import asyncio
import importlib
from datetime import datetime, timezone

from app.config import settings
from app.routers import modules
from app.services.home.tiles import BY_ID, Ctx


class _Prom:
    async def query_many(self, exprs):
        return {k: [] for k in exprs}


def _usage_labels():
    payload = asyncio.run(BY_ID["usage"].compute(Ctx(prom=_Prom(), now=datetime.now(timezone.utc))))
    return [s["label"] for s in payload["stats"]]


def test_analysis_module_follows_the_install(monkeypatch):
    monkeypatch.setattr(settings, "analysis_enabled", False)
    assert modules._platform_available("analysis") is False
    monkeypatch.setattr(settings, "analysis_enabled", True)
    assert modules._platform_available("analysis") is True
    assert modules._platform_available("dbt-projects") is True


def test_usage_tile_drops_bi_views_without_bi(monkeypatch):
    monkeypatch.setattr(settings, "analysis_enabled", False)
    assert "BI dashboard views 24h" not in _usage_labels()
    monkeypatch.setattr(settings, "analysis_enabled", True)
    assert "BI dashboard views 24h" in _usage_labels()


def test_data_analysis_iframe_is_dropped_without_bi(monkeypatch):
    from app.routers import iframes

    monkeypatch.setattr(settings, "analysis_enabled", False)
    try:
        assert "/data-analysis" not in [s.path for s in importlib.reload(iframes).IFRAMES]
    finally:
        monkeypatch.setattr(settings, "analysis_enabled", True)
        assert "/data-analysis" in [s.path for s in importlib.reload(iframes).IFRAMES]
