import pytest

from fast2dev_bi.util import BIError
from fast2dev_bi import warehouse


def test_prepare_requires_platform():
    with pytest.raises(BIError, match="DATA_WAREHOUSE_PLATFORM"):
        warehouse.prepare()


def test_prepare_bigquery_writes_sa(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "bigquery")
    monkeypatch.setenv("GCP_SA_SECRET", "e30=")  # {}
    monkeypatch.setenv("GCP_PROJECT_NAME", "demo")
    called = []

    def fake_run(cmd, **kwargs):
        called.append(list(cmd))

        class R:
            returncode = 0
            stdout = ""

        return R()

    monkeypatch.setattr("fast2dev_bi.warehouse.run", fake_run)
    dwh = warehouse.prepare(tmp_path)
    assert dwh == "bigquery"
    assert (tmp_path / "sa.json").read_text() == "{}"
    assert any(c[0] == "gcloud" for c in called)
    # idempotent
    assert warehouse.prepare(tmp_path) == "bigquery"


def test_prepare_snowflake_writes_key(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "snowflake")
    monkeypatch.setenv("SNOWFLAKE_PRIVATE_KEY", "-----BEGIN KEY-----\nX\n")
    monkeypatch.setenv("SNOWFLAKE_PASSPHRASE", "pw")
    key_dir = tmp_path / "keys"
    monkeypatch.setenv("SNOWFLAKE_KEY_DIR", str(key_dir))
    warehouse.prepare(tmp_path)
    key = key_dir / "rsa_key.p8"
    assert key.exists()
    assert "BEGIN KEY" in key.read_text()
    import os

    assert os.environ["SNOWSQL_PRIVATE_KEY_PASSPHRASE"] == "pw"


def test_prepare_motherduck(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "tok")
    monkeypatch.setenv("MOTHERDUCK_DATABASE", "analytics")
    assert warehouse.prepare(tmp_path) == "motherduck"


def test_prepare_motherduck_requires_token(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.setenv("MOTHERDUCK_DATABASE", "analytics")
    with pytest.raises(BIError, match="MOTHERDUCK_TOKEN"):
        warehouse.prepare(tmp_path)


def test_superset_motherduck_payload(monkeypatch):
    from fast2dev_bi.superset.warehouse import connection_payload

    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "a.b/c")
    monkeypatch.setenv("MOTHERDUCK_DATABASE", "fallback")
    payload = connection_payload("analytics")
    assert payload["engine"] == "motherduck"
    assert payload["sqlalchemy_uri"] == "duckdb:///md:analytics"
    assert connection_payload("")["sqlalchemy_uri"] == "duckdb:///md:fallback"


def test_superset_motherduck_missing_database(monkeypatch):
    from fast2dev_bi.superset.warehouse import connection_payload

    monkeypatch.setenv("DATA_WAREHOUSE_PLATFORM", "motherduck")
    monkeypatch.delenv("MOTHERDUCK_DATABASE", raising=False)
    with pytest.raises(BIError, match="MOTHERDUCK_DATABASE"):
        connection_payload("")
