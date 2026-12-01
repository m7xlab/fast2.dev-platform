"""BigQuery FinOps statistics: ``app/services/stats/finops_views.py`` + ``app/routers/stats.py``."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import settings
from app.routers import nav, stats
from app.security.keycloak import Principal, get_current_principal
from app.services.stats import cache, finops_client
from app.services.stats import finops_views as fv

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
STATS_USER = Principal(
    sub="user-sub",
    username="analyst",
    group_paths=["Data Platform Services/Data_Platform_Stats"],
)
OUTSIDER = Principal(sub="other-sub", username="other", group_paths=["Data Platform Services/Data_Platform"])


@pytest.fixture(autouse=True)
def finops_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "platform_dwh", "bigquery")
    monkeypatch.setattr(settings, "bq_audit_enabled", True)
    monkeypatch.setattr(settings, "bq_audit_billing_export_enabled", False)
    monkeypatch.setattr(settings, "bq_audit_warehouse_project", "acme-dwh")
    monkeypatch.setattr(settings, "bq_audit_warehouse_dataset", "fast2dev_monitoring_bigquery_usage")
    monkeypatch.setattr(settings, "bq_audit_monitoring_dataset", "fast2dev_monitoring_dbt_bigquery_monitoring")
    monkeypatch.setattr(settings, "bq_audit_report_time_zone", "Europe/Vilnius")
    monkeypatch.setattr(settings, "bq_audit_warm_token", SecretStr("warm-secret"))
    cache._LOCAL.clear()


@pytest.fixture
def queries(monkeypatch) -> list[tuple[str, list[Any]]]:
    seen: list[tuple[str, list[Any]]] = []

    async def fake_run(sql: str, params: list[Any] | None = None, *, max_rows: int = 5000):
        seen.append((sql, list(params or [])))
        return [{"value": "x", "label": "X", "spend_mtd": 31.0, "cost": 1.5}]

    monkeypatch.setattr(stats, "run_query", fake_run)
    monkeypatch.setattr(cache, "_get_redis", _no_redis)
    return seen


async def _no_redis():
    return None


@pytest.fixture
def make_client(queries) -> Iterator:
    clients: list[TestClient] = []

    def _make(principal: Principal) -> TestClient:
        app = FastAPI()
        app.include_router(stats.router)
        app.dependency_overrides[get_current_principal] = lambda: principal
        client = TestClient(app)
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.close()


# --------------------------------------------------------------------------- filters


def test_parse_filters_defaults_to_last_30_days():
    f = fv.parse_filters({})
    assert f.range == "30d"
    assert f.date_to == date.today()
    assert f.date_from == date.today() - timedelta(days=29)
    assert fv.parse_filters({"range": "90d"}).date_from == date.today() - timedelta(days=89)
    assert fv.parse_filters({"date_from": "2026-01-01", "date_to": "2026-01-31"}).range is None


@pytest.mark.parametrize(
    "raw",
    [
        {"date_from": "2026-13-01"},
        {"date_from": "2026-03-10", "date_to": "2026-03-01"},
        {"date_from": "2020-01-01", "date_to": "2026-01-01"},
        {"user": "u" * 400},
    ],
)
def test_parse_filters_rejects_bad_input(raw):
    with pytest.raises(fv.InvalidFilter):
        fv.parse_filters(raw)


# --------------------------------------------------------------------------- SQL safety


def test_every_view_binds_filter_values_as_parameters(monkeypatch):
    monkeypatch.setattr(settings, "bq_audit_billing_export_enabled", True)
    hostile = "x'; DROP TABLE t; --"
    f = fv.parse_filters({"project": hostile, "user": hostile, "model": hostile, "time_zone": hostile})
    for name in fv.VIEWS:
        q = fv.build_view(name, f)
        assert hostile not in q.sql, name
        assert "`acme-dwh." in q.sql, name
        for pname, _ptype, _value in q.params:
            assert f"@{pname}" in q.sql, (name, pname)


def test_identifiers_are_validated(monkeypatch):
    monkeypatch.setattr(settings, "bq_audit_warehouse_dataset", "bad`dataset")
    with pytest.raises(RuntimeError):
        fv.build_view("user_totals", fv.parse_filters({}))


def test_time_zone_defaults_to_report_time_zone():
    q = fv.build_view("user_totals", fv.parse_filters({}))
    assert ("time_zone", "STRING", "Europe/Vilnius") in q.params


def test_billing_views_follow_billing_export(monkeypatch):
    f = fv.parse_filters({})
    assert "weekly_spend" not in fv.available_views()
    assert "daily_spend`" in fv.build_view("spend_daily", f).sql
    assert "fast2dev_bq_daily_spend" not in fv.build_view("spend_daily", f).sql

    monkeypatch.setattr(settings, "bq_audit_billing_export_enabled", True)
    assert "weekly_spend" in fv.available_views()
    assert "fast2dev_bq_daily_spend" in fv.build_view("spend_daily", f).sql
    assert "weekly_kpi" in fv.summary_queries(f)


# --------------------------------------------------------------------------- endpoints


def test_not_available_returns_404(make_client, monkeypatch):
    monkeypatch.setattr(settings, "bq_audit_enabled", False)
    client = make_client(ADMIN)
    assert client.get("/api/stats/finops/config").status_code == 404
    assert client.get("/api/stats/finops/views/user_totals").status_code == 404

    monkeypatch.setattr(settings, "bq_audit_enabled", True)
    monkeypatch.setattr(settings, "platform_dwh", "snowflake")
    assert client.get("/api/stats/finops/summary").status_code == 404


def test_requires_stats_group(make_client):
    assert make_client(OUTSIDER).get("/api/stats/finops/config").status_code == 403
    assert make_client(STATS_USER).get("/api/stats/finops/config").status_code == 200


def test_view_returns_rows_and_caches(make_client, queries):
    client = make_client(STATS_USER)
    first = client.get("/api/stats/finops/views/user_totals?date_from=2026-10-01&date_to=2026-10-31")
    assert first.status_code == 200
    assert first.json()["count"] == 1
    client.get("/api/stats/finops/views/user_totals?date_from=2026-10-01&date_to=2026-10-31")
    assert len(queries) == 1
    assert client.get("/api/stats/finops/views/nope").status_code == 404
    assert client.get("/api/stats/finops/views/user_totals?date_from=bad").status_code == 422


def test_summary_mode_and_forecast(make_client):
    body = make_client(STATS_USER).get("/api/stats/finops/summary").json()
    assert body["mode"] == "estimated"
    assert body["spend_mtd"] == 31.0
    assert body["month_forecast"] is not None
    assert body["time_zone"] == "Europe/Vilnius"


def test_warm_requires_token(make_client):
    client = make_client(ADMIN)
    assert client.post("/api/stats/finops/warm", json={"status": "ok"}).status_code == 401
    assert (
        client.post("/api/stats/finops/warm", json={"status": "ok"}, headers={"X-Warm-Token": "wrong"}).status_code
        == 401
    )


def test_warm_failed_run_is_visible_to_admins_only(make_client):
    client = make_client(ADMIN)
    res = client.post(
        "/api/stats/finops/warm",
        json={"status": "failed", "problems": ["dbt-sa cannot read billing export"]},
        headers={"X-Warm-Token": "warm-secret"},
    )
    assert res.status_code == 200
    assert res.json()["warmed"] == 0

    admin_run = make_client(ADMIN).get("/api/stats/finops/config").json()["last_run"]
    user_run = make_client(STATS_USER).get("/api/stats/finops/config").json()["last_run"]
    assert admin_run["status"] == "failed"
    assert admin_run["problems"] == ["dbt-sa cannot read billing export"]
    assert user_run["status"] == "failed"
    assert "problems" not in user_run


def test_warm_ok_prefills_cache(make_client, queries):
    res = make_client(ADMIN).post(
        "/api/stats/finops/warm", json={"status": "ok"}, headers={"X-Warm-Token": "warm-secret"}
    )
    body = res.json()
    assert body["status"] == "ok"
    assert body["failed"] == []
    assert body["warmed"] == (len(fv.available_views()) + 1) * len(fv.RANGES) + 1
    before = len(queries)
    client = make_client(STATS_USER)
    client.get("/api/stats/finops/views/user_totals")
    for preset in fv.RANGES:
        client.get(f"/api/stats/finops/views/user_totals?range={preset}")
        client.get(f"/api/stats/finops/summary?range={preset}")
    client.get("/api/stats/finops/filters")
    assert len(queries) == before


def test_preset_cache_key_is_stable_across_days(monkeypatch):
    import app.services.stats.finops_views as mod

    class Day(date):
        current = date(2026, 11, 11)

        @classmethod
        def today(cls):
            return cls.current

    monkeypatch.setattr(mod, "date", Day)
    first = fv.parse_filters({})
    Day.current = date(2026, 11, 30)
    later = fv.parse_filters({})
    assert first.cache_key() == later.cache_key()
    assert first.date_to != later.date_to
    assert fv.parse_filters({"range": "7d"}).cache_key() != first.cache_key()


def test_custom_dates_are_cached_until_next_refresh(make_client, queries):
    client = make_client(STATS_USER)
    url = "/api/stats/finops/views/model_totals?date_from=2026-09-01&date_to=2026-09-30&model=proj.orders"
    client.get(url)
    client.get(url)
    assert len(queries) == 1
    assert client.get("/api/stats/finops/views/model_totals?range=12d").status_code == 422


# --------------------------------------------------------------------------- navigation


def test_nav_hides_stats_when_finops_unavailable(monkeypatch):
    route = next(r for r in nav.NAV_ROUTES if r["to"] == "/stats")
    assert nav._route_visible(route, ADMIN, {}) is True
    monkeypatch.setattr(settings, "bq_audit_enabled", False)
    assert nav._route_visible(route, ADMIN, {}) is False
    assert finops_client.finops_available() is False
