import json

import pytest

from fast2dev_bi.metabase.warehouse import connection_name, details
from fast2dev_bi.util import BIError


def test_connection_name_prod_vs_test():
    assert connection_name("IvDrive", "feat/x", False) == "ivdrive"
    assert connection_name("IvDrive", "feat/x", True) == "ivdrive_feat/x"


def test_bigquery_payload_uses_analysis_sa(monkeypatch):
    sa = {"type": "service_account", "client_email": "bi@x.iam", "private_key": "k"}
    import base64

    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "bigquery")
    monkeypatch.setenv("GCP_PROJECT_NAME", "demo-proj")
    monkeypatch.setenv("GCP_SA_SECRET", "should-not-use")
    monkeypatch.setenv("GCP_DATA_ANALYSIS_SA_SECRET", base64.b64encode(json.dumps(sa).encode()).decode())
    payload = details(["analytics", "marts"])
    assert payload["engine"] == "bigquery-cloud-sdk"
    assert payload["details"]["project-id"] == "demo-proj"
    assert payload["details"]["dataset-filters-patterns"] == "analytics,marts"
    parsed = json.loads(payload["details"]["service-account-json"])
    assert parsed["client_email"] == "bi@x.iam"


def test_bigquery_falls_back_to_deploy_sa(monkeypatch):
    sa = {"type": "service_account", "client_email": "deploy@x.iam"}
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "bigquery")
    monkeypatch.setenv("GCP_PROJECT_NAME", "demo-proj")
    monkeypatch.setenv("GCP_SA_SECRET", json.dumps(sa))
    payload = details(["analytics"])
    parsed = json.loads(payload["details"]["service-account-json"])
    assert parsed["client_email"] == "deploy@x.iam"


def test_snowflake_payload(monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "snowflake")
    monkeypatch.setenv("SNOWFLAKE_ACCOUNT", "https://xy12345.snowflakecomputing.com")
    monkeypatch.setenv("SNOWFLAKE_USER", "bi")
    monkeypatch.setenv("SNOWFLAKE_WAREHOUSE", "WH")
    monkeypatch.setenv("SNOWFLAKE_ROLE", "ANALYST")
    payload = details(["PUBLIC"])
    assert payload["engine"] == "snowflake"
    assert payload["details"]["account"] == "https://xy12345.snowflakecomputing.com"
    assert payload["details"]["schema-filters-patterns"] == "PUBLIC"


def test_missing_warehouse_env(monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "redshift")
    with pytest.raises(BIError, match="Redshift"):
        details(["public"])


def test_motherduck_payload(monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "tok")
    monkeypatch.setenv("MOTHERDUCK_DATABASE", "analytics")
    payload = details(["marts"])
    assert payload["engine"] == "duckdb"
    assert payload["details"] == {"database_file": "md:analytics", "motherduck_token": "tok"}


@pytest.mark.parametrize("missing", ["MOTHERDUCK_TOKEN", "MOTHERDUCK_DATABASE"])
def test_motherduck_missing_env(monkeypatch, missing):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "tok")
    monkeypatch.setenv("MOTHERDUCK_DATABASE", "analytics")
    monkeypatch.delenv(missing)
    with pytest.raises(BIError, match=missing):
        details(["marts"])
