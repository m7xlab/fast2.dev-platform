"""Data streaming: ``app/services/streaming`` + ``app/routers/streaming.py``."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import settings
from app.db import get_db
from app.routers import nav, streaming
from app.security.keycloak import Principal, get_current_principal
from app.services.streaming import connectors, seatunnel, streaming_available
from app.services.streaming import vault as vault_store

ADMIN = Principal(sub="admin-sub", username="administrator", realm_roles=["admin"])
ENGINEER = Principal(
    sub="user-sub", username="engineer", group_paths=["Data Platform Services/Data_Streaming"], realm_roles=["User"]
)
VIEWER = Principal(
    sub="viewer-sub", username="viewer", group_paths=["Data Platform Services/Data_Streaming"], realm_roles=["Viewer"]
)
OUTSIDER = Principal(sub="other-sub", username="other", group_paths=["Data Platform Services/Data_Platform"])

PG = {
    "name": "orders_cdc",
    "source_type": "postgresql",
    "source": {
        "host": "pg.internal",
        "port": 5432,
        "database": "shop",
        "tables": ["orders", "sales.customers"],
        "slot_name": "data_streaming_slot_orders_cdc",
        "publication_name": "data_replication_publication",
    },
    "sink": {"dataset": "raw_shop"},
    "credentials": {"username": "cdc_user", "password": "s3cret-pw"},
}


class _Expired:
    def isoformat(self) -> str:
        raise AssertionError("row attribute read after commit without refresh")


class Session:
    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}

    async def get(self, _model: type, key: Any, **_kw: Any) -> Any:
        row = self.rows.get(key)
        if row is not None:
            await self.refresh(row)
        return row

    async def refresh(self, obj: Any) -> None:
        if isinstance(obj.updated_at, _Expired):
            obj.updated_at = datetime.now(UTC)

    def add(self, obj: Any) -> None:
        self.rows[obj.name] = obj

    async def delete(self, obj: Any) -> None:
        self.rows.pop(obj.name, None)

    async def commit(self) -> None:
        for row in self.rows.values():
            row.updated_at = _Expired()

    async def execute(self, _stmt: Any) -> Any:
        rows = sorted(self.rows.values(), key=lambda r: r.name)
        for row in rows:
            await self.refresh(row)

        class _Result:
            def scalars(self) -> Any:
                return self

            def all(self) -> list[Any]:
                return rows

        return _Result()


@pytest.fixture(autouse=True)
def streaming_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "streaming_enabled", True)
    monkeypatch.setattr(settings, "seatunnel_internal_url", "http://engine:8080")
    monkeypatch.setattr(settings, "seatunnel_rest_user", "seatunnel")
    monkeypatch.setattr(settings, "seatunnel_rest_password", SecretStr("engine-pw"))
    monkeypatch.setattr(settings, "platform_dwh", "bigquery")
    monkeypatch.setattr(settings, "bq_project_id", "acme-dwh-dev")


@pytest.fixture
def engine(monkeypatch) -> dict[str, Any]:
    state: dict[str, Any] = {"vault": {}, "submitted": [], "stopped": [], "jobs": {}}

    async def write_connection(name: str, data: dict[str, str]) -> None:
        state["vault"][name] = data

    async def read_connection(name: str) -> dict[str, str]:
        if name not in state["vault"]:
            raise vault_store.VaultError("missing")
        return state["vault"][name]

    async def delete_connection(name: str) -> None:
        state["vault"].pop(name, None)

    async def submit_job(config: dict[str, Any], *, job_name: str, restore_job_id: str | None = None) -> dict[str, Any]:
        state["submitted"].append({"config": config, "restore": restore_job_id})
        job_id = restore_job_id or str(1000 + len(state["submitted"]))
        state["jobs"][job_id] = "RUNNING"
        return {"jobId": job_id, "jobName": job_name}

    async def stop_job(job_id: str, *, savepoint: bool = True) -> dict[str, Any]:
        state["stopped"].append((job_id, savepoint))
        state["jobs"][job_id] = "SAVEPOINT_DONE" if savepoint else "CANCELED"
        return {"jobId": job_id}

    async def job_info(job_id: str) -> dict[str, Any]:
        return {"jobStatus": state["jobs"].get(job_id, "UNKNOWN"), "metrics": {"SourceReceivedCount": "7"}}

    async def overview() -> dict[str, Any]:
        return {"projectVersion": "3.1.0", "workers": "1", "runningJobs": "0", "failedJobs": "0"}

    monkeypatch.setattr(vault_store, "write_connection", write_connection)
    monkeypatch.setattr(vault_store, "read_connection", read_connection)
    monkeypatch.setattr(vault_store, "delete_connection", delete_connection)
    monkeypatch.setattr(seatunnel, "submit_job", submit_job)

    async def blocked_tables(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(streaming.discovery, "blocked_tables", blocked_tables)
    monkeypatch.setattr(seatunnel, "stop_job", stop_job)
    monkeypatch.setattr(seatunnel, "job_info", job_info)
    monkeypatch.setattr(seatunnel, "overview", overview)
    return state


@pytest.fixture
def make_client(engine) -> Iterator:
    session = Session()
    clients: list[TestClient] = []

    async def _db():
        yield session

    def _make(principal: Principal) -> TestClient:
        app = FastAPI()
        app.include_router(streaming.router)
        app.dependency_overrides[get_current_principal] = lambda: principal
        app.dependency_overrides[get_db] = _db
        client = TestClient(app)
        clients.append(client)
        return client

    yield _make
    for c in clients:
        c.close()


# --------------------------------------------------------------------------- builders


def test_postgres_job_shape():
    src = connectors.normalize_source("postgresql", PG["source"], "orders_cdc")
    assert src["tables"] == ["public.orders", "sales.customers"]
    sink = connectors.SINKS["bigquery"].normalize({"dataset": "raw_shop"})
    job = connectors.build_job(
        name="orders_cdc",
        source_type="postgresql",
        source=src,
        sink_type="bigquery",
        sink=sink,
        credentials={"username": "u", "password": "p"},
    )
    source = job["source"][0]
    assert job["env"]["job.mode"] == "STREAMING"
    assert job["env"]["job.retry.times"] >= 1000
    assert job["env"]["job.retry.interval.seconds"] == 30
    assert job["env"]["engine.observability.enabled"] is True
    assert source["plugin_name"] == "Postgres-CDC"
    assert source["base-url"] == "jdbc:postgresql://pg.internal:5432/shop"
    assert source["table-names"] == ["shop.public.orders", "shop.sales.customers"]
    assert source["slot.name"] == "data_streaming_slot_orders_cdc"
    assert source["debezium"] == {
        "publication.name": "data_replication_publication",
        "publication.autocreate.mode": "disabled",
    }
    bq = job["sink"][0]
    assert bq["plugin_name"] == "BigQuery"
    assert (bq["project_id"], bq["dataset_id"], bq["table_id"]) == ("acme-dwh-dev", "raw_shop", "${table_name}")
    assert bq["write_mode"] == "batch"
    assert bq["schema_save_mode"] == "CREATE_SCHEMA_WHEN_NOT_EXIST"
    assert [t["plugin_name"] for t in job["transform"]] == ["FilterRowKind", "RowKindExtractor"]
    assert job["transform"][0]["plugin_input"] == [source["plugin_output"]]
    assert job["transform"][1]["custom_field_name"] == "cdc_operation"
    assert bq["plugin_input"] == [job["transform"][1]["plugin_output"]]


def test_upsert_job_has_no_transforms_and_sets_dataset_location(monkeypatch):
    monkeypatch.setattr(settings, "bq_audit_warehouse_dataset_region", "europe-north1")
    src = connectors.normalize_source("postgresql", PG["source"], "orders_cdc")
    sink = connectors.SINKS["bigquery"].normalize({"write_mode": "upsert"})
    job = connectors.build_job(
        name="orders_cdc",
        source_type="postgresql",
        source=src,
        sink_type="bigquery",
        sink=sink,
        credentials={"username": "u", "password": "p"},
    )
    assert job["transform"] == []
    assert job["sink"][0]["plugin_input"] == [job["source"][0]["plugin_output"]]
    assert job["sink"][0]["dataset_location"] == "europe-north1"


def test_mysql_and_mssql_table_names():
    my = connectors.normalize_source("mysql", {"host": "db", "database": "shop", "tables": ["orders"]}, "p")
    assert connectors.build_source("mysql", my, {"username": "u", "password": "p"}, "p")["table-names"] == ["shop.orders"]
    ms = connectors.normalize_source("mssql", {"host": "db", "database": "erp", "tables": ["invoices"]}, "p")
    built = connectors.build_source("mssql", ms, {"username": "u", "password": "p"}, "p")
    assert built["plugin_name"] == "SqlServer-CDC"
    assert built["table-names"] == ["erp.dbo.invoices"]
    assert built["base-url"].startswith("jdbc:sqlserver://db:1433;databaseName=erp")


def test_upsert_mode_requires_existing_tables():
    sink = connectors.SINKS["bigquery"].normalize({"write_mode": "upsert", "table_prefix": "cdc_"})
    built = connectors.SINKS["bigquery"].build(sink)
    assert built["write_mode"] == "streaming"
    assert built["schema_save_mode"] == "ERROR_WHEN_SCHEMA_NOT_EXIST"
    assert built["table_id"] == "cdc_${table_name}"


@pytest.mark.parametrize(
    ("source_type", "cfg"),
    [
        ("oracle", {"host": "db", "database": "x", "tables": ["t"]}),
        ("postgresql", {"host": "db;rm -rf", "database": "x", "tables": ["t"]}),
        ("postgresql", {"host": "db", "database": "x\"; drop", "tables": ["t"]}),
        ("postgresql", {"host": "db", "database": "x", "tables": []}),
        ("postgresql", {"host": "db", "database": "x", "tables": ["a.b.c"]}),
        ("postgresql", {"host": "db", "database": "x", "tables": ["t"], "startup_mode": "never"}),
        ("postgresql", {"host": "db", "database": "x", "tables": ["t"], "port": 99999}),
        ("mysql", {"host": "db", "database": "x", "tables": ["s.t"]}),
        ("mysql", {"host": "db", "database": "x", "tables": ["t"], "server_id": "abc"}),
    ],
)
def test_normalize_source_rejects_bad_input(source_type, cfg):
    with pytest.raises(connectors.InvalidPipeline):
        connectors.normalize_source(source_type, cfg, "pipe")


# --------------------------------------------------------------------------- endpoints


def test_not_enabled_returns_404(make_client, monkeypatch):
    monkeypatch.setattr(settings, "streaming_enabled", False)
    client = make_client(ADMIN)
    assert streaming_available() is False
    assert client.get("/api/streaming/config").status_code == 404
    assert client.get("/api/streaming/pipelines").status_code == 404
    assert client.post("/api/streaming/pipelines", json=PG).status_code == 404


def test_requires_streaming_group(make_client):
    assert make_client(OUTSIDER).get("/api/streaming/config").status_code == 403
    assert make_client(ENGINEER).get("/api/streaming/config").status_code == 200
    assert make_client(ADMIN).get("/api/streaming/config").status_code == 200


def test_config_lists_sources_and_sink(make_client):
    body = make_client(ENGINEER).get("/api/streaming/config").json()
    assert [s["key"] for s in body["sources"]] == ["postgresql", "mysql", "mssql"]
    assert body["sink"]["key"] == "bigquery"
    assert body["engine"]["reachable"] is True


def test_create_stores_credentials_in_vault_only(make_client, engine):
    client = make_client(ENGINEER)
    res = client.post("/api/streaming/pipelines", json=PG)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["job_id"] and body["desired_state"] == "running"
    assert "s3cret-pw" not in res.text and "credentials" not in body
    assert engine["vault"]["orders_cdc"] == {"username": "cdc_user", "password": "s3cret-pw"}
    assert engine["submitted"][0]["config"]["source"][0]["password"] == "s3cret-pw"

    listed = client.get("/api/streaming/pipelines")
    assert "s3cret-pw" not in listed.text
    assert listed.json()["pipelines"][0]["status"]["state"] == "RUNNING"
    assert client.post("/api/streaming/pipelines", json=PG).status_code == 409


def test_create_validates_input(make_client, engine):
    client = make_client(ENGINEER)
    assert client.post("/api/streaming/pipelines", json={**PG, "name": "Bad Name"}).status_code == 422
    assert client.post("/api/streaming/pipelines", json={**PG, "source_type": "oracle"}).status_code == 422
    assert client.post("/api/streaming/pipelines", json={**PG, "sink": {"dataset": "bad-dataset"}}).status_code == 422
    assert engine["vault"] == {}


def test_unsupported_warehouse_is_rejected(make_client, monkeypatch):
    monkeypatch.setattr(settings, "platform_dwh", "snowflake")
    assert make_client(ENGINEER).post("/api/streaming/pipelines", json=PG).status_code == 422


def test_stop_then_start_restores_from_savepoint(make_client, engine):
    client = make_client(ENGINEER)
    job_id = client.post("/api/streaming/pipelines", json=PG).json()["job_id"]
    assert client.post("/api/streaming/pipelines/orders_cdc/start").status_code == 409
    stopped = client.post("/api/streaming/pipelines/orders_cdc/stop")
    assert stopped.status_code == 200 and stopped.json()["desired_state"] == "stopped"
    assert engine["stopped"] == [(job_id, True)]
    started = client.post("/api/streaming/pipelines/orders_cdc/start")
    assert started.status_code == 200
    assert engine["submitted"][-1]["restore"] == job_id


def test_start_is_recorded_as_starting_while_the_engine_restores(make_client, engine, monkeypatch):
    client = make_client(ENGINEER)
    client.post("/api/streaming/pipelines", json={**PG, "start": False})
    seen: list[str] = []
    original = streaming._start

    async def spy(row: Any) -> None:
        seen.append(row.desired_state)
        await original(row)

    monkeypatch.setattr(streaming, "_start", spy)
    started = client.post("/api/streaming/pipelines/orders_cdc/start")
    assert started.status_code == 200, started.text
    assert seen == ["starting"]
    assert started.json()["desired_state"] == "running"


def test_failed_start_does_not_stay_in_starting(make_client, engine, monkeypatch):
    client = make_client(ENGINEER)
    client.post("/api/streaming/pipelines", json={**PG, "start": False})

    async def boom(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise seatunnel.SeaTunnelError("no slots")

    monkeypatch.setattr(seatunnel, "submit_job", boom)
    assert client.post("/api/streaming/pipelines/orders_cdc/start").status_code == 502
    row = next(p for p in client.get("/api/streaming/pipelines").json()["pipelines"] if p["name"] == "orders_cdc")
    assert row["desired_state"] == "stopped" and row["last_error"] == "no slots"


def test_delete_stops_job_and_removes_credentials(make_client, engine):
    client = make_client(ENGINEER)
    job_id = client.post("/api/streaming/pipelines", json=PG).json()["job_id"]
    assert client.delete("/api/streaming/pipelines/orders_cdc").status_code == 200
    assert engine["stopped"] == [(job_id, False)]
    assert engine["vault"] == {}
    assert client.get("/api/streaming/pipelines/orders_cdc").status_code == 404


def test_failed_start_keeps_pipeline_with_error(make_client, engine, monkeypatch):
    async def boom(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise seatunnel.SeaTunnelError("no slots")

    monkeypatch.setattr(seatunnel, "submit_job", boom)
    body = make_client(ENGINEER).post("/api/streaming/pipelines", json=PG).json()
    assert body["job_id"] is None
    assert body["start_error"] == "no slots" and body["last_error"] == "no slots"


# --------------------------------------------------------------------------- navigation


def test_nav_hides_streaming_when_not_deployed(monkeypatch):
    route = next(r for r in nav.NAV_ROUTES if r["to"] == "/data-streaming/init")
    assert nav._route_visible(route, ADMIN, {}) is True
    assert nav._route_visible(route, OUTSIDER, {}) is False
    monkeypatch.setattr(settings, "streaming_enabled", False)
    assert nav._route_visible(route, ADMIN, {}) is False


def test_postgres_slot_and_publication_come_from_the_user():
    base = {"host": "pg.internal", "database": "shop", "tables": ["public.orders"]}
    cfg = connectors.normalize_source(
        "postgresql", {**base, "slot_name": "my_slot", "publication_name": "my_publication"}, "orders_cdc"
    )
    assert cfg["slot_name"] == "my_slot" and cfg["publication_name"] == "my_publication"
    with pytest.raises(connectors.InvalidPipeline, match="replication slot name"):
        connectors.normalize_source("postgresql", {**base, "publication_name": "my_publication"}, "orders_cdc")
    with pytest.raises(connectors.InvalidPipeline, match="publication name"):
        connectors.normalize_source("postgresql", {**base, "slot_name": "my_slot"}, "orders_cdc")


def test_table_count_is_not_limited():
    cfg = {
        "host": "db",
        "database": "shop",
        "tables": [f"public.t{i}" for i in range(500)],
        "slot_name": "s",
        "publication_name": "p",
    }
    assert len(connectors.normalize_source("postgresql", cfg, "big")["tables"]) == 500


def test_engine_error_keeps_the_root_cause():
    from app.services.streaming import seatunnel

    text = (
        '{"status":"fail","message":"FactoryException: ErrorCode:[API-06], ErrorDescription:[Factory initialize failed]'
        " - Unable to create a source\\n\\tat a.b(C.java:1)\\nCaused by: X: ErrorCode:[COMMON-21], "
        "ErrorDescription:['Postgres' tables unsupported: '{\\\"db.s.t\\\":{\\\"c\\\":\\\"_bytea\\\"}}']\\n\\tat d.e(F.java:2)\\\"}"
    )
    text = text.replace('\\\\"}', '"}')
    out = seatunnel._engine_error(400, text)
    assert "tables unsupported" in out and "_bytea" in out and "\tat" not in out and "Factory initialize" not in out
    assert seatunnel._engine_error(500, "plain failure") == "streaming engine answered 500: plain failure"


def test_discovered_tables_are_marked_when_they_cannot_be_streamed():
    from app.services.streaming import discovery

    assert discovery._row("public", "orders", [])["blocked"] is None
    assert discovery._row("public", "orders", [])["name"] == "public.orders"
    assert "pdfs (_bytea)" in discovery._row("m", "shipments", ["pdfs (_bytea)"])["blocked"]
    assert "characters" in discovery._row("public", "my-table", [])["blocked"]
    assert 'ALTER TABLE "public"."orders" REPLICA IDENTITY FULL' in discovery._row("public", "orders", [], "d")["blocked"]
    assert discovery._row("public", "orders", [], "f")["blocked"] is None


def test_table_listing_is_postgres_only_for_now():
    import asyncio

    from app.services.streaming import discovery

    with pytest.raises(connectors.InvalidPipeline, match="by hand"):
        asyncio.run(discovery.list_tables("mysql", {"host": "db", "database": "shop"}, "u", "p"))


def test_start_names_tables_the_engine_cannot_read(make_client, engine, monkeypatch):
    async def blocked_tables(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [{"name": "public.orders", "blocked": "unsupported column type: pdfs (_bytea)"}]

    monkeypatch.setattr(streaming.discovery, "blocked_tables", blocked_tables)
    client = make_client(ENGINEER)
    body = client.post("/api/streaming/pipelines", json=PG).json()
    assert body["job_id"] is None
    assert "public.orders" in body["start_error"] and "_bytea" in body["start_error"]


def test_schema_sources_write_one_dataset_per_schema():
    sink = connectors.SINKS["bigquery"].normalize({"dataset": "streaming"})
    assert connectors.SINKS["bigquery"].build(sink)["dataset_id"] == "streaming"
    sink["dataset_per_schema"] = True
    assert connectors.SINKS["bigquery"].build(sink)["dataset_id"] == "streaming_${schema_name}"


def test_created_postgres_pipeline_uses_a_dataset_per_schema(make_client, engine):
    client = make_client(ENGINEER)
    body = client.post("/api/streaming/pipelines", json=PG).json()
    assert body["sink"]["dataset_per_schema"] is True
    assert engine["submitted"][-1]["config"]["sink"][0]["dataset_id"] == "raw_shop_${schema_name}"


def test_stop_reports_the_engine_state_and_force_cancels(make_client, engine, monkeypatch):
    monkeypatch.setattr(streaming, "_STOP_WAIT_SECONDS", 0)
    client = make_client(ENGINEER)
    job_id = client.post("/api/streaming/pipelines", json=PG).json()["job_id"]

    async def ignored_stop(job: str, *, savepoint: bool = True) -> dict[str, Any]:
        engine["stopped"].append((job, savepoint))
        if not savepoint:
            engine["jobs"][job] = "CANCELED"
        return {"jobId": job}

    monkeypatch.setattr(seatunnel, "stop_job", ignored_stop)
    engine["jobs"][job_id] = "RUNNING"
    stuck = client.post("/api/streaming/pipelines/orders_cdc/stop").json()
    assert stuck["desired_state"] == "stopped" and stuck["status"]["state"] == "RUNNING"
    forced = client.post("/api/streaming/pipelines/orders_cdc/stop?force=true").json()
    assert forced["status"]["state"] == "CANCELED"
    assert engine["stopped"][-1] == (job_id, False)


def test_connection_checks_explain_what_is_wrong():
    from app.services.streaming import discovery

    facts = {
        "version": 160014,
        "wal_level": "logical",
        "in_recovery": False,
        "max_slots": 20,
        "used_slots": 3,
        "can_replicate": True,
    }
    names = {"database": "shop", "publication_name": "pub", "slot_name": "slot"}
    good = discovery.postgres_checks(facts, {"puballtables": True, "tables": 9}, None, 0, **names)
    assert all(c["status"] == "ok" for c in good)
    assert "will be created" in next(c for c in good if c["key"] == "slot")["detail"]

    bad = discovery.postgres_checks(
        {**facts, "wal_level": "replica", "in_recovery": True, "can_replicate": False},
        None,
        {"plugin": "pgoutput", "slot_type": "logical", "database": "shop", "active": True, "wal_status": "reserved", "retained": 0},
        None,
        **names,
    )
    failed = {c["key"] for c in bad if c["status"] == "fail"}
    assert failed == {"primary", "wal_level", "role", "publication", "slot"}

    warned = discovery.postgres_checks(facts, {"puballtables": False, "tables": 4}, None, 2, **names)
    assert next(c for c in warned if c["key"] == "identity")["status"] == "warn"
    reused = discovery.postgres_checks(
        facts,
        {"puballtables": True, "tables": 9},
        {"plugin": "pgoutput", "slot_type": "logical", "database": "shop", "active": False, "wal_status": "reserved", "retained": 5 * 1024 * 1024},
        0,
        **names,
    )
    assert "5 MB" in next(c for c in reused if c["key"] == "slot")["detail"]


def test_job_reads_the_first_load_in_large_chunks_with_a_long_checkpoint_timeout():
    job = connectors.build_job(
        name="orders",
        source_type="postgresql",
        source=connectors.normalize_source("postgresql", PG["source"], "orders"),
        sink_type="bigquery",
        sink=connectors.SINKS["bigquery"].normalize({"dataset": "raw"}),
        credentials={"username": "u", "password": "p"},
    )
    assert job["source"][0]["snapshot.split.size"] == 100000
    assert job["source"][0]["snapshot.fetch.size"] == 5000
    assert job["env"]["checkpoint.timeout"] == 600000


def test_motherduck_job_appends_through_the_duckdb_jdbc_sink(monkeypatch):
    monkeypatch.setattr(settings, "motherduck_database", "analytics")
    src = connectors.normalize_source("postgresql", PG["source"], "orders_cdc")
    sink = connectors.SINKS["motherduck"].normalize({"dataset": "raw_shop", "table_prefix": "cdc_"})
    assert sink == {"project": "analytics", "dataset": "raw_shop", "table_prefix": "cdc_", "write_mode": "append"}
    job = connectors.build_job(
        name="orders_cdc", source_type="postgresql", source=src, sink_type="motherduck",
        sink={**sink, "dataset_per_schema": True}, credentials={"username": "u", "password": "p"},
    )
    md = job["sink"][0]
    assert md["plugin_name"] == "Jdbc"
    assert md["url"] == "jdbc:duckdb:md:analytics"
    assert md["driver"] == "org.duckdb.DuckDBDriver"
    assert md["table"] == "raw_shop_${schema_name}.cdc_${table_name}"
    assert md["enable_upsert"] is False
    assert md["create_index"] is False
    assert (md["user"], md["password"]) == ("duckdb", "")
    assert md["data_save_mode"] == "APPEND_DATA"
    assert "token" not in str(md).lower()
    assert md["plugin_input"] == [job["transform"][1]["plugin_output"]]


@pytest.mark.parametrize("cfg", [{"write_mode": "upsert"}, {"project": "bad name"}, {"dataset": "a-b"}])
def test_motherduck_sink_rejects_upsert_and_bad_names(monkeypatch, cfg):
    monkeypatch.setattr(settings, "motherduck_database", "analytics")
    with pytest.raises(connectors.InvalidPipeline):
        connectors.SINKS["motherduck"].normalize(cfg)


def test_motherduck_sink_needs_a_database(monkeypatch):
    monkeypatch.setattr(settings, "motherduck_database", "")
    with pytest.raises(connectors.InvalidPipeline, match="database"):
        connectors.SINKS["motherduck"].normalize({})


def test_motherduck_target_schemas_follow_the_source_schemas():
    sink = {"dataset": "raw_shop", "dataset_per_schema": True}
    assert connectors.target_schemas(sink, ["public.orders", "sales.customers", "public.items"]) == [
        "raw_shop_public", "raw_shop_sales"]
    assert connectors.target_schemas({"dataset": "raw_shop"}, ["orders"]) == ["raw_shop"]


def test_motherduck_pipeline_creates_its_schemas_before_the_engine_starts(make_client, engine, monkeypatch):
    from app.services.streaming import motherduck

    calls: list[tuple[str, list[str]]] = []

    async def ensure_schemas(database: str, schemas: list[str]) -> None:
        calls.append((database, schemas))

    monkeypatch.setattr(settings, "platform_dwh", "motherduck")
    monkeypatch.setattr(settings, "motherduck_database", "analytics")
    monkeypatch.setattr(motherduck, "ensure_schemas", ensure_schemas)
    body = make_client(ENGINEER).post("/api/streaming/pipelines", json=PG).json()
    assert body["sink_type"] == "motherduck" and body["start_error"] is None
    assert calls == [("analytics", ["raw_shop_public", "raw_shop_sales"])]
    assert engine["submitted"][0]["config"]["sink"][0]["url"] == "jdbc:duckdb:md:analytics"


def test_motherduck_schema_failure_keeps_the_pipeline_stopped(make_client, engine, monkeypatch):
    from app.services.streaming import motherduck

    async def ensure_schemas(database: str, schemas: list[str]) -> None:
        raise motherduck.MotherDuckError("could not create the MotherDuck schemas raw_shop_public: denied")

    monkeypatch.setattr(settings, "platform_dwh", "motherduck")
    monkeypatch.setattr(settings, "motherduck_database", "analytics")
    monkeypatch.setattr(motherduck, "ensure_schemas", ensure_schemas)
    body = make_client(ENGINEER).post("/api/streaming/pipelines", json=PG).json()
    assert body["job_id"] is None and "denied" in body["start_error"]
    assert engine["submitted"] == []


def test_replica_identity_is_read_as_text():
    from app.services.streaming import discovery

    assert "c.relreplident::text AS replica_identity" in discovery._POSTGRES_TABLES
    assert "c.relreplident <> 'f'" in discovery._POSTGRES_NO_IDENTITY


def test_viewer_cannot_change_pipelines(make_client):
    c = make_client(VIEWER)
    assert c.post("/api/streaming/test-connection", json={}).status_code == 403
    assert c.delete("/api/streaming/pipelines/orders").status_code == 403
