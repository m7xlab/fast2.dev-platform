"""Phase 2 secret generation: template -> vault structure file, through the real parser."""
import json
import stat
from pathlib import Path

import pytest

from utils.customer_secret_manager_operations import CustomerSecretManager

TEMPLATE = {
    "airflow": {
        "connections": {"aws": "airflow_conn_aws"},
    },
    "global-object-storage": {
        "root-buckets-secrets": {
            "airflow-fast2dev-bucket-admin": {
                "CONSOLE_ACCESS_KEY": "random_10",
                "CONSOLE_SECRET_KEY": "random",
            },
        },
    },
    "data-governance": {
        "root-secrets": {"adminPassword": "random", "literal": "fixed", "blank": ""},
        "kafka": {
            "client": "datahub_kafka_client_password",
            "jaas": "datahub_kafka_jaas",
            "copy": "ref:data-governance/root-secrets/adminPassword",
        },
    },
    "meta": {
        "identity": {"customer": "customer", "domain": "domain"},
    },
}


class _Manager(CustomerSecretManager):
    def __init__(self):
        self._initialized = True
        self.secrets_cache = {}
        self.customer = "acme"
        self.domain_name = "example.com"


@pytest.fixture()
def workdir(monkeypatch, tmp_path):
    template = tmp_path / "utils/templates/secret_structure_template/customer_vault_structure.json"
    template.parent.mkdir(parents=True)
    template.write_text(json.dumps(TEMPLATE))
    secrets = tmp_path / "secrets"
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(secrets))
    monkeypatch.chdir(tmp_path)
    return secrets


def test_structure_is_generated_from_the_template(workdir):
    out = workdir / "acme_customer_vault_structure.json"
    result = _Manager().create_temp_file(str(out))

    assert json.loads(out.read_text()) == result
    assert stat.S_IMODE(out.stat().st_mode) == 0o600

    root = result["data-governance"]["root-secrets"]
    assert root["literal"] == "fixed"
    assert root["blank"] == "EMPTY"
    assert len(root["adminPassword"]) == 32 and root["adminPassword"].isalnum()

    kafka = result["data-governance"]["kafka"]
    assert kafka["client"] == root["adminPassword"]
    assert kafka["copy"] == root["adminPassword"]
    assert f'password="{root["adminPassword"]}"' in kafka["jaas"]

    bucket = result["global-object-storage"]["root-buckets-secrets"]["airflow-fast2dev-bucket-admin"]
    assert len(bucket["CONSOLE_ACCESS_KEY"]) == 10
    assert result["meta"]["identity"] == {"customer": "acme", "domain": "example.com"}


def test_forward_reference_keeps_its_placeholder(workdir):
    result = _Manager().create_temp_file(str(workdir / "acme_customer_vault_structure.json"))
    prefix = "global-object-storage/root-buckets-secrets/airflow-fast2dev-bucket-admin"
    assert result["airflow"]["connections"]["aws"].startswith(
        f"aws://ref:{prefix}/CONSOLE_ACCESS_KEY:ref:{prefix}/CONSOLE_SECRET_KEY@/"
    )


def test_second_run_preserves_generated_values(workdir):
    out = workdir / "acme_customer_vault_structure.json"
    first = _Manager().create_temp_file(str(out))
    second = _Manager().create_temp_file(str(out))
    assert second == first


def test_run_writes_the_structure_file(workdir):
    result = _Manager().run()
    out = Path(result["temp_file_path"])
    assert result["status"] == "success"
    assert out == workdir / "acme_customer_vault_structure.json"
    assert json.loads(out.read_text())["meta"]["identity"]["customer"] == "acme"
    assert any("Temporary secrets file created" in message for message in result["messages"])

    again = _Manager().run()
    assert again["status"] == "success"
    assert any("Reused existing secrets file" in message for message in again["messages"])


def test_run_reports_errors_as_a_result_dict(workdir, monkeypatch):
    manager = _Manager()
    monkeypatch.setattr(manager, "create_temp_file", lambda path: (_ for _ in ()).throw(OSError("disk full")))
    assert manager.run() == {"status": "error", "error": "disk full"}
