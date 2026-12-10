from fast2dev_dbt_runner import datahub_results as dr

ENV = {"DATAHUB_ENABLED": "True", "DATAHUB_GMS_URL": "http://gms:8080", "DATAHUB_GMS_TOKEN": "t",
       "DBT_PROJECT_NAME": "proj", "DATA_WAREHOUSE_PLATFORM": "BigQuery"}


def test_recipe_sends_only_results():
    r = dr.build_recipe("/tmp/target", ENV)
    cfg = r["source"]["config"]
    assert r["pipeline_name"] == "dbt-results-proj"
    assert cfg["target_platform"] == "bigquery"
    assert cfg["env"] == "PROD"
    assert cfg["run_results_paths"] == ["/tmp/target/run_results.json"]
    enabled = cfg["entities_enabled"]
    assert enabled["test_results"] == "YES" and enabled["model_performance"] == "YES"
    assert enabled["models"] == "NO"
    assert r["sink"]["config"] == {"server": "http://gms:8080", "token": "t"}


def test_skips_when_disabled_or_wrong_command(tmp_path):
    assert dr.send_dbt_results("seed", str(tmp_path), ENV) is False
    assert dr.send_dbt_results("test", str(tmp_path), {**ENV, "DATAHUB_ENABLED": "false"}) is False


def test_skips_without_artifacts(tmp_path):
    assert dr.send_dbt_results("test", str(tmp_path), ENV) is False


def test_recipe_maps_motherduck_to_duckdb_platform():
    r = dr.build_recipe("/tmp/target", {**ENV, "DATA_WAREHOUSE_PLATFORM": "MotherDuck"})
    assert r["source"]["config"]["target_platform"] == "duckdb"
