from fast2dev_bi.superset.tables import databases_and_schemas, tables_from_manifest


def _node(name, schema="analytics", database="demo", resource_type="model", materialized="table", **extra):
    return {
        "name": name,
        "alias": name,
        "schema": schema,
        "database": database,
        "resource_type": resource_type,
        "config": {"materialized": materialized},
        "description": extra.get("description", ""),
    }


def test_tables_skip_tests_f2dq_ephemeral():
    manifest = {
        "nodes": {
            "model.p.customers": _node("customers", description="who buys"),
            "test.p.not_null": _node("not_null_customers_id", resource_type="test"),
            "model.f2dq.metrics": _node("f2dq_metrics"),
            "model.p.staging": _node("stg_tmp", materialized="ephemeral"),
            "seed.p.codes": _node("codes", resource_type="seed", schema="raw"),
            "snapshot.p.snp": _node("snp_x", resource_type="snapshot", schema="snapshots"),
        }
    }
    tables = tables_from_manifest(manifest)
    assert set(tables) == {"analytics.customers", "raw.codes"}
    assert tables["analytics.customers"]["description"] == "who buys"


def test_single_database_and_schemas():
    manifest = {
        "nodes": {
            "model.p.a": _node("a", schema="marts"),
            "model.p.b": _node("b", schema="staging"),
        }
    }
    database, schemas = databases_and_schemas(manifest)
    assert database == "demo"
    assert schemas == {"marts", "staging"}


def test_multiple_databases_error():
    manifest = {
        "nodes": {
            "model.p.a": _node("a", database="one"),
            "model.p.b": _node("b", database="two"),
        }
    }
    try:
        databases_and_schemas(manifest)
    except ValueError as exc:
        assert "multiple databases" in str(exc)
    else:
        raise AssertionError("expected ValueError")
