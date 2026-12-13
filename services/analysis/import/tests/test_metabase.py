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
    assert payload["details"] == {"database_file": "md:analytics"}


def test_motherduck_missing_database(monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.delenv("MOTHERDUCK_DATABASE", raising=False)
    with pytest.raises(BIError, match="MOTHERDUCK_DATABASE"):
        details(["marts"])


class _Resp:
    def __init__(self, payload=None):
        self.payload = payload or {}
        self.status_code = 200
        self.text = ""

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def test_motherduck_tables_outside_project_schemas_are_hidden():
    from fast2dev_bi.metabase.client import MetabaseClient

    client = MetabaseClient("http://mb", "key")
    calls = []
    tables = [
        {"id": 1, "schema": "marts", "visibility_type": None},
        {"id": 2, "schema": "dev_feature_x", "visibility_type": None},
        {"id": 3, "schema": "e2e_test_main", "visibility_type": None},
        {"id": 4, "schema": "e2e_test_old", "visibility_type": "hidden"},
        {"id": 5, "schema": "Staging", "visibility_type": None},
    ]
    client.session.get = lambda url, params=None: calls.append(("GET", url, params)) or _Resp({"tables": tables})
    client.session.put = lambda url, json=None: calls.append(("PUT", url, json)) or _Resp()
    assert client.hide_other_schemas(7, ["marts", "staging"]) == [2, 3]
    assert calls == [
        ("GET", "http://mb/api/database/7/metadata", {"include_hidden": "true"}),
        ("PUT", "http://mb/api/table", {"ids": [2, 3], "visibility_type": "hidden"}),
    ]


def test_nothing_to_hide_sends_no_update():
    from fast2dev_bi.metabase.client import MetabaseClient

    client = MetabaseClient("http://mb", "key")
    client.session.get = lambda url, params=None: _Resp({"tables": [{"id": 1, "schema": "marts"}]})
    client.session.put = lambda *a, **k: pytest.fail("no update expected")
    assert client.hide_other_schemas(7, ["marts"]) == []
