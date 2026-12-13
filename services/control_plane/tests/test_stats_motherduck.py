"""MotherDuck statistics: storage/query endpoints and dbt run times from Airflow facts."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.deps import Principal
from app.models.metric_facts import AirflowDag, AirflowTaskInstanceFact
from app.routers import stats as router
from app.services.metric_facts import store
from app.services.stats import motherduck as md
from metric_facts_db import FactsDb

USER = Principal(sub="u", username="analyst", realm_roles=["User"])
NOW = datetime.now(timezone.utc)


@pytest.fixture
def motherduck(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(md.settings, "platform_dwh", "motherduck")
    monkeypatch.setattr(md.settings, "motherduck_database", "m7xlab_data")

    async def _cached(key: str, ttl: int, producer: Any) -> Any:
        return await producer()

    monkeypatch.setattr(router, "cached", _cached)
    calls: list[tuple[str, Any]] = []

    def _query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        calls.append((" ".join(sql.split()), params))
        if "query_history" in sql:
            raise RuntimeError("MDExternalException: Query History is not available on your plan.")
        return [{"database_name": "m7xlab_data", "total_bytes": 10}]

    monkeypatch.setattr(md, "_query_sync", _query)
    return calls


def test_endpoints_are_404_on_other_warehouses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(md.settings, "platform_dwh", "bigquery")
    with pytest.raises(Exception) as err:
        asyncio.run(router.motherduck_storage(_p=USER))
    assert getattr(err.value, "status_code", None) == 404


def test_config_reports_missing_query_history(motherduck) -> None:
    out = asyncio.run(router.motherduck_config(_p=USER))
    assert out == {"warehouse": "motherduck", "database": "m7xlab_data", "query_history": False, "max_days": 90}


def test_queries_fall_back_when_plan_lacks_history(motherduck) -> None:
    out = asyncio.run(router.motherduck_queries(days=7, _p=USER))
    assert out["available"] is False and "Business plan" in out["reason"]


def test_storage_and_trend_pass_clamped_days(motherduck) -> None:
    assert asyncio.run(router.motherduck_storage(_p=USER))["count"] == 1
    out = asyncio.run(router.motherduck_storage_trend(days=500, _p=USER))
    assert out["days"] == 90
    assert motherduck[-1][1] == [90]
    assert "storage_info_history" in motherduck[-1][0]


def test_other_query_errors_are_502(motherduck, monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(sql: str, params: Any = None) -> Any:
        raise RuntimeError("connection reset")

    monkeypatch.setattr(md, "_query_sync", _boom)
    with pytest.raises(Exception) as err:
        asyncio.run(router.motherduck_storage(_p=USER))
    assert getattr(err.value, "status_code", None) == 502


def test_plain_values_are_json_ready() -> None:
    from decimal import Decimal

    assert md._plain(Decimal("1.5")) == 1.5
    assert md._plain(timedelta(minutes=2)) == 120.0
    assert md._plain(datetime(2026, 12, 12, tzinfo=timezone.utc)).startswith("2026-12-12")


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    facts = FactsDb()
    monkeypatch.setattr(store, "open_session", facts.open_session)
    report = tmp_path / "ivdrive_global"
    report.mkdir()
    (report / "dbt_manifest.json").write_text(json.dumps({"nodes": {
        "model.p.stg_trips": {"name": "stg_trips", "resource_type": "model"},
        "test.p.unique_stg_trips_id": {"name": "unique_stg_trips_id", "resource_type": "test"},
    }}))
    import app.services.quality.registry as registry

    monkeypatch.setattr(registry, "REPORTS_ROOT", tmp_path)
    md._manifest_cache.clear()
    yield facts
    facts.close()


def _ti(dag: str, task: str, seconds: float, state: str = "success", age_days: int = 1) -> AirflowTaskInstanceFact:
    start = NOW - timedelta(days=age_days)
    return AirflowTaskInstanceFact(
        dag_id=dag, run_id=f"r{age_days}{seconds}", task_id=task, map_index=-1, state=state,
        start_date=start, end_date=start + timedelta(seconds=seconds), duration=seconds,
        synced_at=NOW, first_terminal_state=state,
    )


def test_dbt_runs_classify_and_aggregate(db: FactsDb) -> None:
    with db.session() as s:
        s.add_all([
            AirflowDag(dag_id="etl", is_e2e=False),
            AirflowDag(dag_id="e2e_etl", is_e2e=True),
            _ti("etl", "models.p.staging.stg_trips", 40),
            _ti("etl", "models.p.staging.stg_trips", 60, state="failed", age_days=2),
            _ti("etl", "models.p.staging.unique_stg_trips_id", 5),
            _ti("etl", "seed_all_models", 9),
            _ti("e2e_etl", "models.p.staging.stg_trips", 999),
            _ti("etl", "models.p.staging.stg_trips", 500, age_days=40),
        ])
        s.commit()

    rows = {r["node"]: r for r in asyncio.run(md.dbt_runs(30))}
    assert set(rows) == {"stg_trips", "unique_stg_trips_id"}
    trips = rows["stg_trips"]
    assert (trips["resource_type"], trips["runs"], trips["failed"]) == ("model", 2, 1)
    assert trips["avg_seconds"] == 50 and trips["max_seconds"] == 60
    assert rows["unique_stg_trips_id"]["resource_type"] == "test"


@pytest.mark.parametrize("dwh,finops,visible", [
    ("motherduck", False, True),
    ("bigquery", True, True),
    ("bigquery", False, False),
    ("snowflake", False, False),
])
def test_stats_route_follows_the_warehouse(monkeypatch: pytest.MonkeyPatch, dwh: str, finops: bool, visible: bool) -> None:
    from app.routers import nav

    monkeypatch.setattr(md.settings, "platform_dwh", dwh)
    monkeypatch.setattr(nav, "finops_available", lambda: finops)
    route = next(r for r in nav.NAV_ROUTES if r.get("to") == "/stats")
    admin = Principal(sub="a", username="admin", realm_roles=["Admin"])
    flags = {route["feature_flag"]: True}
    assert nav._route_visible(route, admin, flags) is visible


def test_connect_keeps_duckdb_files_out_of_the_read_only_home(monkeypatch, tmp_path):
    import sys
    import types

    seen = {}
    fake = types.SimpleNamespace(connect=lambda path, config: seen.update(path=path, config=config) or "con")
    monkeypatch.setitem(sys.modules, "duckdb", fake)
    monkeypatch.setattr(md, "_token", lambda: "tok")
    monkeypatch.setattr(md, "DUCKDB_HOME", str(tmp_path / "duckdb-home"))
    assert md.connect("analytics") == "con"
    assert (tmp_path / "duckdb-home" / "extensions").is_dir()
    assert seen["path"] == "md:analytics"
    assert seen["config"]["home_directory"] == str(tmp_path / "duckdb-home")
    assert seen["config"]["extension_directory"].startswith(seen["config"]["home_directory"])
