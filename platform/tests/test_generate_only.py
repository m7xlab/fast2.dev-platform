"""--generate-only: every file is written, nothing reaches a cloud, a cluster or a git remote."""
import base64
import importlib.util
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from cli import generate_only as go
from cli.main import DeploymentManager
from cli.state import DeploymentState
from tests.test_deployer_contract import DATA_SERVICES, INFRA_SERVICES
from utils import helm_utils

PLATFORM_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("command,remote,label", [
    (["kubectl", "--kubeconfig", "k", "get", "pods"], True, "kubectl get"),
    ("helm upgrade -i a b", True, "helm upgrade"),
    (["terragrunt", "apply", "--all"], True, "terragrunt apply"),
    ("KUBECONFIG=x kubectl apply -f -", True, "kubectl apply"),
    (["bash", "-c", "kubectl get ns"], True, "kubectl get"),
    ("echo s3cr3t | vault kv put secret/x", True, "vault kv"),
    (["git", "-C", "repo", "push"], True, "git push"),
    (["git", "clone", "https://example.com/r.git"], True, "git clone"),
    (["git", "init"], False, "git init"),
    (["git", "commit", "-m", "fix push"], False, "git commit"),
    (["ssh-keygen", "-t", "ed25519", "-f", "key"], False, None),
    (["python", "render.py"], False, None),
])
def test_remote_commands_are_recognised(command, remote, label):
    assert go.is_remote(command) is remote
    if label:
        assert go.describe(command) == label


def test_description_never_carries_arguments():
    command = ["kubectl", "create", "secret", "generic", "x", "--from-literal=password=hunter2"]
    assert "hunter2" not in go.describe(command)


def test_guard_skips_remote_calls_and_keeps_local_ones(tmp_path):
    originals = (subprocess.run, subprocess.Popen, os.system, urllib.request.urlopen,
                 requests.sessions.Session.request)
    with go.OfflineGuard(echo=None) as guard:
        skipped = subprocess.run(["kubectl", "delete", "ns", "x"], capture_output=True, text=True)
        assert skipped.returncode == 0 and skipped.stdout == ""
        assert subprocess.Popen(["helm", "status", "x"]).wait() == 0
        local = subprocess.run(["python3", "-c", "print('ok')"], capture_output=True, text=True)
        assert local.stdout.strip() == "ok"
        with pytest.raises(requests.exceptions.ConnectionError):
            requests.get("https://login.example.com/realms/acme")
        with pytest.raises(OSError):
            urllib.request.urlopen("https://login.example.com")
    assert guard.skipped == ["kubectl delete", "helm status", "http login.example.com", "http login.example.com"]
    assert (subprocess.run, subprocess.Popen, os.system, urllib.request.urlopen,
            requests.sessions.Session.request) == originals


def test_strict_guard_refuses_remote_calls():
    with go.OfflineGuard(strict=True, echo=None):
        with pytest.raises(go.RemoteCallBlocked):
            subprocess.run(["gcloud", "auth", "list"])


def test_environment_points_tools_at_the_placeholder(monkeypatch):
    monkeypatch.setenv("KUBECONFIG", "/home/me/.kube/config")
    monkeypatch.delenv(helm_utils.GENERATE_ONLY_ENV, raising=False)
    with go.generate_only_environment(echo=None):
        assert os.environ["KUBECONFIG"] == str(go.PLACEHOLDER_KUBECONFIG)
        assert helm_utils.generate_only()
    assert os.environ["KUBECONFIG"] == "/home/me/.kube/config"
    assert not helm_utils.generate_only()


def test_placeholder_kubeconfig_points_at_no_real_cluster():
    text = go.PLACEHOLDER_KUBECONFIG.read_text()
    assert "server: https://dry-run-k8s-cluster.local:6443" in text
    assert json.loads(go.placeholder_sa_json())["type"] == "service_account"


def test_pod_waits_return_at_once(monkeypatch):
    monkeypatch.setenv(helm_utils.GENERATE_ONLY_ENV, "1")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("kubectl was called"))
    helm_utils.wait_for_pods_ready("app=x", "ns", "/nonexistent")
    assert helm_utils.pods_exist("app=x", "ns", "/nonexistent") is False
    helm_utils.add_or_keep_helm_repo("repo", "https://example.com/charts")


def test_state_without_progress_keeps_only_answers(tmp_path):
    path = tmp_path / "generated_state.json"
    state = DeploymentState(path=str(path), record_progress=False)
    state.config = {"customer": "acme"}
    state.kubeconfig_path = str(go.PLACEHOLDER_KUBECONFIG)
    for flag in DeploymentState.PHASE_FLAGS:
        setattr(state, flag, True)
    state.mark_service_deployed("data_services", "5.0_data_orchestration")
    state.save_state()

    saved = json.loads(path.read_text())
    assert saved["config"] == {"customer": "acme"}
    assert saved["kubeconfig_path"] is None
    assert not any(saved[flag] for flag in DeploymentState.PHASE_FLAGS)
    assert saved["deployed_services"] == {"infrastructure_services": {}, "data_services": {}}


def test_state_saves_back_to_the_file_it_was_loaded_from(tmp_path):
    path = tmp_path / "custom_state.json"
    path.write_text(json.dumps({"config": {"customer": "acme"}}))
    state = DeploymentState()
    state.load_state(str(path))
    state.secrets_generated = True
    state.save_state()
    assert json.loads(path.read_text())["secrets_generated"] is True


def _manager(tmp_path, dry_run=True):
    state = DeploymentState(path=str(tmp_path / "state.json"), record_progress=not dry_run)
    state.config = {"customer": "acme"}
    return DeploymentManager(state, dry_run=dry_run)


def test_generate_only_keeps_secret_files_and_manifest(tmp_path, monkeypatch):
    import cli.main as main
    from cli.state import vault_structure_path

    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    vault_structure_path("acme").write_text("{}")
    calls = []
    monkeypatch.setattr(main, "mark_phase_used", lambda *a, **k: calls.append("mark"))
    monkeypatch.setattr(main, "cleanup_customer_secrets", lambda *a, **k: calls.append("cleanup") or [])
    manager = _manager(tmp_path)
    monkeypatch.setattr(manager, "phase_6_finalize", lambda: True)
    assert manager.run_phase(6)
    assert calls == []


def test_a_later_phase_runs_on_its_own_once_secrets_exist(tmp_path, monkeypatch):
    from cli.state import vault_structure_path

    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    manager = _manager(tmp_path)
    ran = []
    monkeypatch.setattr(manager, "phase_5_data_services", lambda: ran.append(manager.state.infra_services_deployed) or True)
    assert not manager.run_phase(5)
    vault_structure_path("acme").write_text("{}")
    assert manager.run_phase(5)
    assert ran == [True]
    assert manager.state.kubeconfig_path == str(go.PLACEHOLDER_KUBECONFIG)


def test_finalize_is_skipped(tmp_path, monkeypatch):
    import utils.infrastructure_deployment_operator as ido

    monkeypatch.setattr(ido, "InfrastructureDeploymentOperator", lambda *a, **k: pytest.fail("finalize ran"))
    assert _manager(tmp_path).phase_6_finalize()


def test_deploy_time_checks_are_skipped(tmp_path, monkeypatch):
    import cli.main as main

    monkeypatch.setattr(main, "safe_select", lambda *a, **k: pytest.fail("asked the user"))
    manager = _manager(tmp_path)
    assert manager._verify_deploy_keys_configured()
    assert manager._verify_dns_nameserver_configuration()
    assert manager._verify_keycloak_configuration()
    assert manager._collect_kubeconfig_path()
    assert manager.state.kubeconfig_path == str(go.PLACEHOLDER_KUBECONFIG)


def test_service_accounts_fall_back_to_the_placeholder(tmp_path):
    manager = _manager(tmp_path)
    manager.non_interactive = True
    secrets = {}
    assert manager._generate_only_service_accounts(secrets)
    expected = base64.b64encode(go.placeholder_sa_json().encode()).decode()
    assert secrets == {"data_platform_sa_json": expected, "data_analysis_sa_json": expected}


def test_terragrunt_is_not_run(monkeypatch, tmp_path):
    from deployers.clouds import google_cloud

    manager = SimpleNamespace(dry_run=True, terragrunt_dir=str(tmp_path), logger=SimpleNamespace(info=lambda *a: None))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a command ran"))
    result = google_cloud.GoogleCloudManager.deploy_gcp_terragrunt(manager)
    assert result == {"output": "", "status": "success"}


def test_encryption_key_is_not_printed(tmp_path, monkeypatch, capsys, caplog):
    from cli.state import vault_structure_path
    from utils import infrastructure_deployment_operator as ido

    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    vault_structure_path("acme").write_text("{}")
    operator = ido.InfrastructureDeploymentOperator(
        customer="acme", cloud_provider="gcp", git_provider="github",
        git_repo_url="https://github.com/acme/files.git", git_access_token=None,
        kube_config_path="/nonexistent", dry_run=True,
    )
    caplog.set_level("INFO")
    operator.save_encryption_key()
    key = operator.encryption_key if isinstance(operator.encryption_key, str) else operator.encryption_key.decode()
    assert key not in capsys.readouterr().out
    assert key not in caplog.text
    assert operator.git_access_token == "dry-run"


@pytest.fixture(scope="module")
def platform_copy(tmp_path_factory):
    """A throwaway copy of the platform so rendering never touches the repo."""
    root = tmp_path_factory.mktemp("generate-only") / "platform"
    shutil.copytree(
        PLATFORM_DIR, root,
        ignore=shutil.ignore_patterns(".venv", ".git", "__pycache__", "node_modules", ".pytest_cache",
                                      ".terragrunt-cache", ".terraform", "state", "graphify-out"),
    )
    return root


@pytest.fixture(scope="module")
def generated_secrets(platform_copy):
    from utils.customer_secret_manager_operations import CustomerSecretManager, SingletonBase

    secrets_dir = platform_copy / "cli/state/secrets"
    secrets_dir.mkdir(parents=True)
    previous_dir, previous_env = os.getcwd(), os.environ.get("FAST2DEV_SECRETS_DIR")
    os.chdir(platform_copy)
    os.environ["FAST2DEV_SECRETS_DIR"] = str(secrets_dir)
    SingletonBase._instances.pop(CustomerSecretManager, None)
    sa = base64.b64encode(go.placeholder_sa_json().encode()).decode()
    try:
        result = CustomerSecretManager(
            user_email="ops@example.com", customer="acme", domain_name="example.com",
            data_analysis_platform="superset", data_warehouse_platform="bigquery",
            bigquery_project_id="acme-bq", bigquery_region="EU",
            data_platform_sa_json=sa, data_analysis_sa_json=sa, data_streaming_sa_json=sa,
            project_id="acme-project", project_region="europe-west1", git_provider="github",
            dag_repo_url="https://github.com/acme/dags.git", data_repo_url="https://github.com/acme/data.git",
            data_repo_main_branch="main", repo_access_method="deploy_keys", cloud_provider="gcp",
            platform_admin_username="platform-admin", platform_admin_email="admin@example.com",
            platform_admin_password="Change-me-123",
        ).run()
    finally:
        SingletonBase._instances.pop(CustomerSecretManager, None)
        os.chdir(previous_dir)
        if previous_env is None:
            os.environ.pop("FAST2DEV_SECRETS_DIR", None)
        else:
            os.environ["FAST2DEV_SECRETS_DIR"] = previous_env
    assert result["status"] == "success", result
    return secrets_dir


ALL_DEPLOYERS = (
    [("infra_services", name, cls) for name, cls in INFRA_SERVICES.items()]
    + [("data_services", name, cls) for name, cls in DATA_SERVICES.items()]
)


@pytest.mark.parametrize("group,service_file,class_name", ALL_DEPLOYERS)
def test_every_deployer_renders_without_a_cluster(platform_copy, generated_secrets, monkeypatch,
                                                  group, service_file, class_name):
    monkeypatch.chdir(platform_copy)
    monkeypatch.syspath_prepend(str(platform_copy))
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(generated_secrets))
    sleeps = []

    def no_waiting(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 5:
            raise AssertionError(f"{service_file} waits for a cluster in generate-only")

    monkeypatch.setattr(time, "sleep", no_waiting)

    name = "infrastructure_services" if group == "infra_services" else "data_services"
    config = json.loads(Path(f"cli/config/{name}_config.json").read_text())[name]
    state = SimpleNamespace(
        config={
            "customer": "acme", "domain_name": "example.com", "user_email": "ops@example.com",
            "cloud_provider": "gcp", "gcp_project_id": "acme-project", "project_region": "europe-west1",
            "platform_environment": "development", "streaming_enabled": True,
            "secrets_cert_provider": "selfsigned", "infra_external_ip": "203.0.113.10",
        },
        kubeconfig_path=str(go.PLACEHOLDER_KUBECONFIG),
        is_service_deployed=lambda *a: False,
    )
    manager = DeploymentManager(state, dry_run=True)
    if group == "infra_services":
        params = manager._prepare_service_parameters(service_file, config[service_file], {})
        params.setdefault("customer", "acme")
    else:
        params = manager._prepare_data_service_parameters(service_file, config[service_file], {})

    spec = importlib.util.spec_from_file_location(
        f"generate_only_{service_file}", platform_copy / "deployers/services" / group / f"{service_file}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    started = time.time()
    with go.generate_only_environment(strict=False, echo=None) as guard:
        getattr(module, class_name)(**params).run()

    assert not [call for call in guard.skipped if call.split()[-1] in ("delete", "apply", "upgrade", "install", "push")]
    written = [p for p in go.files_written_since(started, platform_copy) if p.parts[0] == "charts"]
    assert written, f"{service_file} wrote no chart values"


def test_hub_lists_every_backend_without_a_cluster(platform_copy, generated_secrets, monkeypatch):
    monkeypatch.chdir(platform_copy)
    spec = importlib.util.spec_from_file_location(
        "generate_only_hub", platform_copy / "deployers/services/data_services/13.0_data_mcp_hub.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    hub = module.PlatformMcpHub(chart_version="0.1.0", cloud_provider="gcp", customer="acme",
                                domain_name="example.com", metadata_collector=None,
                                kube_config_path=str(go.PLACEHOLDER_KUBECONFIG), dry_run=True)
    with go.generate_only_environment(strict=True, echo=None):
        names = [target["name"] for target in hub.detect_backends()]
    assert names == list(hub.backend_catalog)
