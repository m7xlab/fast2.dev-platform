"""``get_secret_from_vault`` reads the generated vault structure file the same way everywhere."""
import importlib.util
import json
from pathlib import Path

import pytest

PLATFORM_DIR = Path(__file__).resolve().parents[1]

READERS = [
    ("deployers/services/data_services/1.0_cicd_workload_runner.py", "Platformk8sGitRunner"),
    ("deployers/services/data_services/4.0_data_replication.py", "PlatformDataReplication"),
    ("deployers/services/data_services/4.5_data_streaming.py", "PlatformDataStreaming"),
    ("deployers/services/data_services/5.0_data_orchestration.py", "PlatformDataOrchestration"),
    ("deployers/services/data_services/6.0_data_modeling.py", "PlatformDataModeling"),
    ("deployers/services/data_services/7.0_data_governance.py", "DataGovernanceDeployer"),
    ("deployers/services/data_services/8.0_data_analysis.py", "DataAnalysisDeployer"),
    ("deployers/services/infra_services/7.0_services_monitoring.py", "PlatformMonitoring"),
    ("deployers/services/infra_services/9.0_idp_sso_manager.py", "IdpSsoManager"),
    ("utils/customer_data_platform_repository_operator.py", "CustomerDataPlatformRepositoryOperator"),
]

VAULT_STRUCTURE = {
    "idp-sso": {
        "root-secrets": {"username": "admin", "empty": ""},
        "sso-clients-secrets": {"grafana": {"ClientID": "grafana-client"}},
    },
}


@pytest.fixture(params=READERS, ids=[Path(path).stem for path, _ in READERS])
def reader(request, tmp_path):
    module_file, class_name = request.param
    spec = importlib.util.spec_from_file_location(
        f"vault_lookup_{Path(module_file).stem}", PLATFORM_DIR / module_file
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = getattr(module, class_name)
    instance = cls.__new__(cls)
    secret_file = tmp_path / "acme_customer_vault_structure.json"
    secret_file.write_text(json.dumps(VAULT_STRUCTURE))
    instance.secret_file = str(secret_file)
    return instance


def test_returns_the_stored_value(reader):
    assert reader.get_secret_from_vault("username", "/idp-sso/root-secrets/") == "admin"
    assert reader.get_secret_from_vault(secret_name="username", secret_path="idp-sso/root-secrets") == "admin"
    assert reader.get_secret_from_vault("empty", "/idp-sso/root-secrets/") == ""


def test_reads_nested_paths(reader):
    assert reader.get_secret_from_vault("ClientID", "/idp-sso/sso-clients-secrets/grafana/") == "grafana-client"


def test_missing_path_raises_key_error(reader):
    with pytest.raises(KeyError, match="not found in vault structure"):
        reader.get_secret_from_vault("username", "/idp-sso/missing/")


def test_missing_secret_raises_key_error(reader):
    with pytest.raises(KeyError, match="Secret missing not found at path"):
        reader.get_secret_from_vault("missing", "/idp-sso/root-secrets/")


def test_missing_file_raises(reader):
    reader.secret_file = reader.secret_file + ".absent"
    with pytest.raises(FileNotFoundError):
        reader.get_secret_from_vault("username", "/idp-sso/root-secrets/")
