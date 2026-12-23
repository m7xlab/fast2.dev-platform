"""dbt init follows the warehouse (types, schema, freshness) and the cloud (GCP project), independently."""
import asyncio
from pathlib import Path

import yaml

from app.config import settings
from app.services.dbt_init import project as project_mod
from app.services.dbt_init import renderer
from app.services.dbt_init import schema_from_airbyte as gen

TRIPS = {
    "stream": {
        "name": "trips",
        "namespace": "public",
        "jsonSchema": {
            "properties": {
                "id": {"type": ["null", "integer"], "airbyte_type": "integer"},
                "distance_km": {"type": ["null", "number"]},
                "started_at": {"type": ["null", "string"], "format": "date-time", "airbyte_type": "timestamp_with_timezone"},
                "service_date": {"type": ["null", "string"], "format": "date"},
                "active": {"type": ["null", "boolean"]},
                "plate": {"type": ["null", "string"]},
                "start_latitude": {"type": ["null", "number"]},
                "home_lat": {"type": ["null", "number"]},
                "email": {"type": ["null", "string"]},
            }
        },
    },
    "config": {"primaryKey": [["id"]]},
}


def test_motherduck_columns_use_duckdb_types():
    source, _ = gen.create_source_yml_dict(TRIPS, "stg_trips", "trips", "motherduck")
    types = {c["name"]: c["data_type"] for c in source["columns"]}
    assert types == {
        "id": "bigint", "distance_km": "decimal(38,9)", "started_at": "timestamp", "service_date": "date",
        "active": "boolean", "plate": "varchar", "start_latitude": "decimal(38,9)", "home_lat": "decimal(38,9)",
        "email": "varchar",
    }


def test_bigquery_types_are_unchanged():
    source, _ = gen.create_source_yml_dict(TRIPS, "stg_trips", "trips")
    types = {c["name"]: c["data_type"] for c in source["columns"]}
    assert types["id"] == "integer" and types["distance_km"] == "numeric" and types["active"] == "bool"


def test_freshness_warns_only_and_sits_under_config():
    source, _ = gen.create_source_yml_dict(TRIPS, "stg_trips", "trips", "motherduck")
    assert "freshness" not in source and "loaded_at_field" not in source
    assert source["config"] == {
        "freshness": {"warn_after": {"count": 24, "period": "hour"}},
        "loaded_at_field": "_airbyte_extracted_at",
    }


def test_personal_data_columns_are_recognised():
    for name in ("start_latitude", "home_lat", "longitude", "email", "phone_number", "password_hash", "totp_secret", "ip_address"):
        assert gen.is_personal_data_column(name), name
    for name in ("id", "plate", "trip_id", "location_id", "late_fee", "updated_at", "distance_km"):
        assert not gen.is_personal_data_column(name), name


def _airbyte(monkeypatch, namespace_definition="custom_format", fmt="raw_sys_ivdrive", prefix=""):
    conn = {
        "connectionId": "c1", "destinationId": "d1", "namespaceDefinition": namespace_definition,
        "namespaceFormat": fmt, "prefix": prefix, "syncCatalog": {"streams": [TRIPS]},
    }
    dest = {
        "workspaceId": "w1", "destinationId": "d1",
        "connectionConfiguration": {"destination_path": "md:m7xlab_data", "schema": "fast2dev_data_raw_data"},
    }

    async def conns(_ws):
        return {"connections": [conn]}

    async def dests(_ws):
        return {"destinations": [dest]}

    monkeypatch.setattr(gen.airbyte_client, "list_connections_config_api", conns)
    monkeypatch.setattr(gen.airbyte_client, "list_destinations_config_api", dests)


def test_motherduck_sources_point_at_the_destination_schema(tmp_path: Path, monkeypatch):
    _airbyte(monkeypatch)
    summary = asyncio.run(gen.generate_schemas_from_airbyte(
        tmp_path, workspace_id="w1", connection_ids=["c1"], data_warehouse_platform="motherduck"))
    doc = yaml.safe_load((tmp_path / "models" / "source.yml").read_text())
    src = doc["sources"][0]
    assert (src["name"], src["schema"], src["database"]) == ("fast2dev_data_raw_data", "fast2dev_data_raw_data", "m7xlab_data")
    assert any("ignores the namespace" in w for w in summary["warnings"])


def test_staging_stub_leaves_out_personal_data(tmp_path: Path, monkeypatch):
    _airbyte(monkeypatch)
    asyncio.run(gen.generate_schemas_from_airbyte(
        tmp_path, workspace_id="w1", connection_ids=["c1"], data_warehouse_platform="motherduck"))
    sql = (tmp_path / "models" / "staging" / "fast2dev_data_raw_data" / "stg_trips.sql").read_text()
    assert sql.startswith("-- Left out as possible personal data: start_latitude, home_lat, email.")
    select = sql.split("select", 2)[2]
    assert "latitude" not in select and "home_lat" not in select and '"plate"' in select
    model = yaml.safe_load((tmp_path / "models" / "staging" / "fast2dev_data_raw_data" / "stg_trips.yml").read_text())
    assert "email" not in {c["name"] for c in model["models"][0]["columns"]}


def test_other_warehouses_keep_every_column(tmp_path: Path, monkeypatch):
    _airbyte(monkeypatch)
    asyncio.run(gen.generate_schemas_from_airbyte(
        tmp_path, workspace_id="w1", connection_ids=["c1"], data_warehouse_platform="bigquery"))
    sql = next((tmp_path / "models" / "staging").rglob("stg_trips.sql")).read_text()
    assert "Left out as possible personal data" not in sql
    assert "email" in sql and "home_lat" in sql


def test_two_connections_into_one_schema_share_one_source(tmp_path: Path, monkeypatch):
    other = {**TRIPS, "stream": {**TRIPS["stream"], "name": "users"}}
    conns = {"connections": [
        {"connectionId": "c1", "destinationId": "d1", "prefix": "a_", "syncCatalog": {"streams": [TRIPS]}},
        {"connectionId": "c2", "destinationId": "d1", "prefix": "b_", "syncCatalog": {"streams": [other]}},
    ]}
    dest = {"workspaceId": "w1", "destinationId": "d1",
            "connectionConfiguration": {"destination_path": "md:db", "schema": "raw"}}

    async def c(_ws):
        return conns

    async def d(_ws):
        return {"destinations": [dest]}

    monkeypatch.setattr(gen.airbyte_client, "list_connections_config_api", c)
    monkeypatch.setattr(gen.airbyte_client, "list_destinations_config_api", d)
    asyncio.run(gen.generate_schemas_from_airbyte(
        tmp_path, workspace_id="w1", connection_ids=["c1", "c2"], data_warehouse_platform="motherduck"))
    sources = yaml.safe_load((tmp_path / "models" / "source.yml").read_text())["sources"]
    assert len(sources) == 1
    assert [t["name"] for t in sources[0]["tables"]] == ["a_trips", "b_users"]


def _defaults(monkeypatch, dwh, cloud, payload=None):
    monkeypatch.setattr(settings, "platform_dwh", dwh)
    monkeypatch.setattr(settings, "cloud_provider", cloud)
    monkeypatch.setattr(settings, "bq_project_id", "acme-gcp")
    monkeypatch.setattr(settings, "bq_sa_impersonate_email", None)
    return project_mod._apply_platform_defaults({"dbt_project_name": "p", **(payload or {})})


def test_self_managed_motherduck_has_no_gcp_values(monkeypatch):
    out = _defaults(monkeypatch, "motherduck", "self-managed")
    assert not out.get("gcp_project_id") and not out.get("gcp_project_sa_email")


def test_gcp_cloud_with_snowflake_keeps_the_gcp_project_for_workloads(monkeypatch):
    out = _defaults(monkeypatch, "snowflake", "gcp")
    assert out["gcp_project_id"] == "acme-gcp"
    assert not out.get("gcp_project_sa_email")


def test_bigquery_keeps_project_and_service_account(monkeypatch):
    out = _defaults(monkeypatch, "bigquery", "self-managed")
    assert out["gcp_project_id"] == "acme-gcp"
    assert out["gcp_project_sa_email"] == "dbt-sa@acme-gcp.iam.gserviceaccount.com"


def test_repository_url_falls_back_to_the_platform_default(monkeypatch):
    out = _defaults(monkeypatch, "motherduck", "self-managed", {"data_model_repository_url": None})
    assert out["data_model_repository_url"] == settings.data_model_repo_url


def test_airflow_variables_never_render_none(monkeypatch):
    for op in ("bash", "k8s", "api", "gke"):
        text = renderer.render_templates(op, {
            "dbt_project_name": "p", "data_warehouse_platform": "motherduck", "project_level": "DEV",
            "gcp_project_id": None, "data_model_repository_url": "https://github.com/acme/models.git",
        })["dbt_airflow_variables.yml"]
        assert "'None'" not in text, op
        assert "GIT_URL: 'https://github.com/acme/models.git'" in text


def test_project_vars_need_no_airflow_context(tmp_path: Path):
    (tmp_path / "dbt_project.yml").write_text("name: p\nmodels:\n  p:\n    +materialized: view\n")
    project_mod._patch_dbt_project_yml(tmp_path, {"dbt_project_name": "p", "dbt_project_owner": "o"})
    doc = yaml.safe_load((tmp_path / "dbt_project.yml").read_text())
    assert set(doc["vars"]) == {"execution_date"}


def test_init_options_follow_warehouse_and_cloud(monkeypatch):
    from app.routers import dbt_init as route

    monkeypatch.setattr(settings, "bq_project_id", "acme-gcp")
    monkeypatch.setattr(settings, "bq_sa_impersonate_email", None)
    monkeypatch.setattr(settings, "platform_dwh", "motherduck")
    monkeypatch.setattr(settings, "cloud_provider", "self-managed")
    assert not route._uses_gcp_project() and route._default_sa_email() is None
    monkeypatch.setattr(settings, "cloud_provider", "gcp")
    assert route._uses_gcp_project() and route._default_sa_email() is None
    monkeypatch.setattr(settings, "platform_dwh", "bigquery")
    assert route._default_sa_email() == "dbt-sa@acme-gcp.iam.gserviceaccount.com"


def test_form_values_cannot_add_yaml_keys():
    import yaml

    for op in ("bash", "k8s", "api", "gke"):
        text = renderer.render_templates(op, {
            "dbt_project_name": "p", "data_warehouse_platform": "bigquery", "project_level": "DEV",
            "data_model_repository_url": "https://github.com/acme/models.git",
            "dbt_dag_tag": "x'\n  OPERATOR: 'evil",
        })["dbt_airflow_variables.yml"]
        variables = next(iter(yaml.safe_load(text).values()))
        assert variables.get("OPERATOR") != "evil"
        assert "evil" in str(variables.get("DAG_TAG"))
