import asyncio
from datetime import datetime, timezone

from app.security.keycloak import Principal
from app.services.home import tiles
from app.services.home.service import ordered, visible_tiles
from app.services.home.tiles import BY_ID, DEFAULT_ORDER, TILES, Ctx

NOW = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)


class FakeProm:
    def __init__(self, results):
        self.results = results
        self.seen: list[str] = []

    async def query_many(self, exprs):
        self.seen.extend(exprs.values())
        return {k: self.results.get(k, []) for k in exprs}

    async def query(self, expr):
        self.seen.append(expr)
        return self.results.get("_single", [])

    async def query_range(self, expr, start, end, step="1d"):
        self.seen.append(expr)
        key = "range_ok" if "last_success" in expr else "range_failed" if "daily_failed" in expr else "_range"
        return self.results.get(key, [])


def run(tile_id, results):
    prom = FakeProm(results)
    return asyncio.run(BY_ID[tile_id].compute(Ctx(prom=prom, now=NOW))), prom


def test_ratio_status_thresholds():
    assert tiles.ratio_status(0.99) == "ok"
    assert tiles.ratio_status(0.92) == "warn"
    assert tiles.ratio_status(0.5) == "bad"
    assert tiles.ratio_status(None) == "unknown"
    assert tiles.worst("ok", "unknown", "warn") == "warn"
    assert tiles.worst("unknown") == "unknown"


def test_replication_month_ratio_and_red_on_recent_failure():
    data, prom = run("replication", {
        "ok": [({"day": "2026-11-20"}, 9), ({"day": "2026-11-21"}, 10)],
        "failed": [({"day": "2026-11-21"}, 1)],
        "failed_1h": [({}, 1)],
    })
    assert data["value"] == 95.0
    assert data["status"] == "bad"
    assert data["series"] == [{"x": "2026-11-20", "y": 100.0}, {"x": "2026-11-21", "y": 90.9}]
    assert any('day=~"2026-11-.*"' in q for q in prom.seen)


def test_dags_exclude_health_check_and_list_failing():
    data, prom = run("dags", {
        "ok": [({"day": "2026-11-21"}, 3)],
        "failed": [({"day": "2026-11-21"}, 1)],
        "failed_now": [({"dag_id": "etl"}, 1)],
    })
    assert all('dag_id!="fast2dev_health_check"' in q for q in prom.seen if "fast2dev_airflow_dag_runs" in q)
    assert 'sum(fast2dev_airflow_dag_info{paused="false", dag_id!="fast2dev_health_check"})' in prom.seen
    assert data["value"] == 75.0 and data["status"] == "bad"
    assert data["rows"][0]["label"] == "etl"


def test_tasks_overall_counts_retries():
    data, _ = run("tasks", {"states": [({"outcome": "success"}, 90), ({"outcome": "failed"}, 10)], "tries": [({}, 120)]})
    assert data["value"] == 90.0
    overall = next(s for s in data["stats"] if s["label"].startswith("Overall"))
    assert overall["value"] == 75.0


def test_streaming_without_pipelines_is_calm():
    data, _ = run("streaming", {"pipelines": [({"pipeline": "p", "desired_state": "stopped", "job_status": "not_found"}, 1)]})
    assert data["status"] == "ok" and data["value"] is None


def test_streaming_down_pipeline_is_red():
    data, _ = run("streaming", {
        "uptime": [({}, 0.999)],
        "pipelines": [({"pipeline": "mes", "desired_state": "running", "job_status": "failed"}, 1)],
    })
    assert data["status"] == "bad"
    assert data["rows"][0]["label"] == "mes"


def test_cicd_split_by_template_from_workflow_runs():
    data, prom = run("cicd", {"runs": [
        ({"template": "f2d-dbt-branch", "phase": "Succeeded"}, 8), ({"template": "f2d-dbt-branch", "phase": "Failed"}, 2),
        ({"template": "f2d-e2e-run", "phase": "Failed"}, 1), ({"template": "f2d-dbt-main", "phase": "Succeeded"}, 5),
    ]})
    labels = {r["label"]: r["value"] for r in data["rows"]}
    assert labels == {"Branch": 80, "Pull request": None, "Main": 100}
    assert data["value"] == 86.7
    assert any("fast2dev_cicd_runs" in q for q in prom.seen)


def test_alerts_count_prometheus_rules_too():
    data, _ = run("alerts", {"_single": [({"alertname": "PVCNearlyFull", "alertstate": "firing", "severity": "warning",
                                          "persistentvolumeclaim": "data-0"}, 1)]})
    assert data["value"] == 1 and data["status"] == "warn"
    assert data["rows"][0]["label"] == "PVCNearlyFull · data-0"


def test_month_window_starts_at_first_of_month():
    assert Ctx(prom=None, now=NOW).month_window == f"{21 * 86400 + 12 * 3600}s"


def test_layout_order_keeps_user_order_and_appends_new_tiles():
    allowed = ["dags", "replication", "alerts"]
    assert ordered(["alerts", "gone", "dags"], allowed) == ["alerts", "dags", "replication"]
    assert ordered(None, allowed) == [t for t in DEFAULT_ORDER if t in allowed]


def test_visibility_follows_modules_and_admin_only():
    user = Principal(sub="1", username="u", realm_roles=["user"], group_paths=[])
    ids = {t.id for t in visible_tiles(user, {"replication", "home"})}
    assert "replication" in ids and "usage" not in ids and "dags" not in ids


def test_tile_ids_unique():
    assert len({t.id for t in TILES}) == len(TILES)


def test_flow_lanes_mark_down_pipeline_red_and_stopped_calm():
    data, _ = run("flow", {
        "pipes": [({"pipeline": "a", "desired_state": "running", "job_status": "running", "source": "postgresql", "sink": "bigquery"}, 1),
                  ({"pipeline": "b", "desired_state": "running", "job_status": "failed"}, 1),
                  ({"pipeline": "c", "desired_state": "stopped", "job_status": "not_found"}, 1)],
        "rate": [({"pipeline": "a"}, 20.0)],
        "names": [({"connection_id": "x", "connection_name": "Shop → BigQuery", "destination_name": "BigQuery"}, 1)],
        "month_bytes": [({"connection_id": "x"}, 5e6)],
        "running": [({"connection_id": "x"}, 1)],
    })
    lanes = {l["label"]: l for l in data["lanes"]}
    assert lanes["a"]["state"] == "flowing" and lanes["a"]["speed"] == 1.0
    assert lanes["b"]["state"] == "failed" and data["status"] == "bad"
    assert lanes["c"]["rate"] == "stopped"
    assert lanes["Shop → BigQuery"]["state"] == "flowing"


def test_flow_lanes_put_failed_and_flowing_first():
    data, _ = run("flow", {
        "pipes": [({"pipeline": "a", "desired_state": "stopped", "job_status": "not_found"}, 1),
                  ({"pipeline": "b", "desired_state": "running", "job_status": "running"}, 1),
                  ({"pipeline": "c", "desired_state": "running", "job_status": "failed"}, 1)],
        "rate": [({"pipeline": "b"}, 3.0)],
        "names": [({"connection_id": "x", "connection_name": "Shop", "destination_name": "BigQuery"}, 1)],
        "month_bytes": [({"connection_id": "x"}, 5e6)],
    })
    assert [l["state"] for l in data["lanes"]] == ["failed", "flowing", "idle", "stopped"]


def test_replication_leaders_rows_are_tagged_by_ranking():
    data, _ = run("replication_top", {
        "names": [({"connection_id": "x", "connection_name": "Shop"}, 1)],
        "seconds": [({"connection_id": "x"}, 120)],
        "bytes": [({"connection_id": "x"}, 5e6)],
    })
    assert [(r["hint"], r["unit"]) for r in data["rows"]] == [("slowest", "seconds"), ("largest", "bytes")]


def test_replication_lanes_show_each_sync_of_the_last_24_hours():
    end = NOW.timestamp()
    data, _ = run("flow", {
        "names": [({"connection_id": "x", "connection_name": "Shop", "destination_name": "MotherDuck"}, 1)],
        "month_bytes": [({"connection_id": "x"}, 5e6), ({"connection_id": "gone"}, 1e6)],
        "range_ok": [({"connection_id": "x"}, [(end - 7200, end - 30 * 3600), (end - 3600, end - 5400),
                                              (end - 300, end - 5400), (end, end - 600)])],
        "range_failed": [({"connection_id": "x"}, [(end - 4000, 0.0), (end - 3700, 1.0), (end, 1.0)])],
    })
    lanes = {l["label"]: l for l in data["lanes"]}
    shop = lanes["Shop"]
    assert shop["timeline"]["end"] - shop["timeline"]["start"] == 24 * 3600
    assert shop["timeline"]["events"] == [
        {"at": end - 5400, "state": "ok"}, {"at": end - 3700, "state": "failed"}, {"at": end - 600, "state": "ok"}]
    assert shop["rate"] == "last sync 10 min ago"
    removed = lanes["Removed connection"]
    assert removed["kind"] == "Replication · gone" and removed["rate"] == "no sync in 24 h"


def test_running_sync_is_a_dot_at_now():
    data, _ = run("flow", {
        "names": [({"connection_id": "x", "connection_name": "Shop"}, 1)],
        "month_bytes": [({"connection_id": "x"}, 5e6)],
        "running": [({"connection_id": "x"}, 1)],
    })
    events = data["lanes"][0]["timeline"]["events"]
    assert events == [{"at": NOW.timestamp(), "state": "running"}] and data["lanes"][0]["rate"] == "syncing now"


def test_retry_after_a_failure_still_shows_the_running_dot():
    data, _ = run("flow", {
        "names": [({"connection_id": "x", "connection_name": "Shop"}, 1)],
        "month_bytes": [({"connection_id": "x"}, 5e6)],
        "failed_today": [({"connection_id": "x"}, 1)],
        "running": [({"connection_id": "x"}, 1)],
    })
    lane = data["lanes"][0]
    assert lane["state"] == "failed"
    assert {"at": NOW.timestamp(), "state": "running"} in lane["timeline"]["events"]
