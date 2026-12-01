"""Phase 6 encrypts the deployment files; --from-repo must put every one of them back."""
import json
import os
import shutil
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from cli import restore
from cli.state import vault_structure_path
from utils import infrastructure_deployment_operator as ido
from utils import vault_structure_sync as vss

FILES = {
    "terraform/google_cloud/terragrunt/bi-platform/env.yaml": b"region: europe-west1\n",
    "terraform/google_cloud/terragrunt/bi-platform/08-dbt_deploy_sa/sa_key.txt": b"sa-key-content\n",
    "charts/infra_services_charts/traefik_lb/values.yaml": b"deployment:\n  replicas: 1\n",
    "charts/infra_services_charts/idp_sso_manager/acme_realm.json": b'{"realm": "acme"}\n',
    "charts/data_services_charts/data_analysis/superset/values.yaml": b"image:\n  tag: 6.1.0\n",
    "charts/data_services_charts/data_replication/values.yaml": b"global:\n  edition: community\n",
}
STATE = {"config": {"customer": "acme", "cloud_provider": "gcp", "gcp_terraform_state": "remote"}}
SECRETS = {"idp-sso": {"root-secrets": {"adminPassword": "pw-1"}}}


def _operator(workdir: Path, state_file: Path) -> ido.InfrastructureDeploymentOperator:
    operator = object.__new__(ido.InfrastructureDeploymentOperator)
    operator.customer = "acme"
    operator.cloud_provider = "gcp"
    operator.terraform_state = "remote"
    operator.bi_tool = "superset"
    operator.written_files = []
    operator._previous_tree = None
    operator._secrets_refreshed = True
    operator.working_dir = str(workdir / "repo")
    operator.encryption_key = Fernet.generate_key().decode()
    operator.state_file = str(state_file)
    operator.dry_run = False
    return operator


@pytest.fixture()
def encrypted_repo(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.chdir(source)
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(source / "secrets"))
    for rel, content in FILES.items():
        Path(rel).parent.mkdir(parents=True, exist_ok=True)
        Path(rel).write_bytes(content)
    vault_structure_path("acme").parent.mkdir(parents=True, exist_ok=True)
    vault_structure_path("acme").write_text(json.dumps(SECRETS))
    state_file = source / "cli/state/deployment_state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(STATE))

    operator = _operator(tmp_path, state_file)
    operator._prepare_and_encrypt_files(operator._get_infrastructure_mappings())
    operator._prepare_installer_files()
    return Path(operator.working_dir), operator.encryption_key


def test_every_file_comes_back_byte_for_byte(encrypted_repo, tmp_path, monkeypatch):
    repo, key = encrypted_repo
    target = tmp_path / "fresh"
    target.mkdir()
    monkeypatch.chdir(target)
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(target / "secrets"))

    plan = restore.build_plan(repo, key, "cli/state/deployment_state.json")
    assert (plan.customer, plan.cloud_provider) == ("acme", "gcp")
    restore.write_plan(plan)

    for rel, content in FILES.items():
        assert Path(rel).read_bytes() == content, rel
    assert json.loads(vault_structure_path("acme").read_text()) == SECRETS
    assert json.loads(Path("cli/state/deployment_state.json").read_text()) == STATE
    for private in (vault_structure_path("acme"), Path("cli/state/deployment_state.json"),
                    Path("terraform/google_cloud/terragrunt/bi-platform/08-dbt_deploy_sa/sa_key.txt")):
        assert oct(private.stat().st_mode & 0o777) == "0o600", private


def test_repository_files_are_encrypted(encrypted_repo):
    repo, _ = encrypted_repo
    for path in repo.rglob("*"):
        if path.is_file():
            assert b"adminPassword" not in path.read_bytes()
            assert b"replicas" not in path.read_bytes()


def test_wrong_key_writes_nothing(encrypted_repo, tmp_path, monkeypatch):
    repo, _ = encrypted_repo
    monkeypatch.chdir(tmp_path)
    with pytest.raises(restore.RestoreError, match="does not decrypt"):
        restore.build_plan(repo, Fernet.generate_key().decode(), "state.json")


def test_existing_files_are_not_overwritten_without_consent(encrypted_repo, tmp_path, monkeypatch):
    repo, key = encrypted_repo
    target = tmp_path / "busy"
    (target / "charts/infra_services_charts/traefik_lb").mkdir(parents=True)
    (target / "charts/infra_services_charts/traefik_lb/values.yaml").write_text("local edit\n")
    monkeypatch.chdir(target)
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(target / "secrets"))
    monkeypatch.setattr(restore, "clone", lambda url, dest, token=None: shutil.copytree(repo, dest))

    with pytest.raises(restore.RestoreError, match="nothing was written"):
        restore.restore_from_repo("https://example.com/acme.git", key, "state.json", echo=lambda *_: None)
    assert (target / "charts/infra_services_charts/traefik_lb/values.yaml").read_text() == "local edit\n"
    assert not vault_structure_path("acme").exists()

    restore.restore_from_repo("https://example.com/acme.git", key, "state.json",
                              confirm=lambda existing: True, echo=lambda *_: None)
    assert (target / "charts/infra_services_charts/traefik_lb/values.yaml").read_bytes() == FILES[
        "charts/infra_services_charts/traefik_lb/values.yaml"]


def test_files_from_an_older_key_are_reported(encrypted_repo, tmp_path, monkeypatch):
    repo, key = encrypted_repo
    stale = repo / "k8s-data-platform-services-deployment/old_service/values.yaml"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(Fernet(Fernet.generate_key()).encrypt(b"old"))
    monkeypatch.chdir(tmp_path)
    plan = restore.build_plan(repo, key, "state.json")
    assert plan.undecryptable == ["k8s-data-platform-services-deployment/old_service/values.yaml"]


def test_clone_error_never_shows_the_token(monkeypatch, tmp_path):
    class Result:
        returncode = 128
        stderr = "fatal: could not read from https://oauth2:tok-123@example.com/acme.git"

    monkeypatch.setattr(restore.subprocess, "run", lambda *a, **k: Result())
    with pytest.raises(restore.RestoreError) as exc:
        restore.clone("https://example.com/acme.git", tmp_path / "r", "tok-123")
    assert "tok-123" not in str(exc.value)


def test_key_sources_in_order(tmp_path, monkeypatch):
    key_file = tmp_path / "k"
    key_file.write_text("from-file\n")
    monkeypatch.setenv("FAST2DEV_DEPLOYMENT_KEY", "from-env")
    monkeypatch.setattr(vss, "read_encryption_key", lambda kubeconfig: "from-vault")
    assert restore.resolve_key(str(key_file), "kc") == "from-file"
    assert restore.resolve_key(None, "kc") == "from-env"
    monkeypatch.delenv("FAST2DEV_DEPLOYMENT_KEY")
    assert restore.resolve_key(None, "kc") == "from-vault"
    assert restore.resolve_key(None, None) is None


def test_secrets_file_is_refreshed_from_vault(tmp_path, monkeypatch, capsys, caplog):
    structure = tmp_path / "acme_customer_vault_structure.json"
    structure.write_text(json.dumps({
        "data-governance": {"root-secrets": {"accessToken": "old-token", "adminPassword": "same"}},
        "cert-manager": {"email": "ops@example.com"},
    }))
    monkeypatch.setattr(vss, "read_paths", lambda paths, kubeconfig, namespace="vault": {
        "data-governance/root-secrets": {"accessToken": "new-token", "adminPassword": "same", "extra": "added"},
    })
    caplog.set_level("INFO")
    stats = vss.refresh_from_vault(str(structure), "kc")
    assert stats == {"paths": 2, "in_vault": 1, "changed": 1, "added": 1}
    data = json.loads(structure.read_text())
    assert data["data-governance"]["root-secrets"] == {"accessToken": "new-token", "adminPassword": "same", "extra": "added"}
    assert data["cert-manager"] == {"email": "ops@example.com"}
    assert oct(structure.stat().st_mode & 0o777) == "0o600"
    out = capsys.readouterr().out + caplog.text
    assert "new-token" not in out and "old-token" not in out


def test_local_key_copy_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    operator = _operator(tmp_path, tmp_path / "state.json")
    operator._write_local_key_copy()
    path = Path(operator.local_key_path())
    assert path.read_text() == operator.encryption_key
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"


def test_recorded_deploy_commands_come_back(tmp_path, monkeypatch):
    from cli import command_record

    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.chdir(source)
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(source / "secrets"))
    vault_structure_path("acme").parent.mkdir(parents=True, exist_ok=True)
    vault_structure_path("acme").write_text(json.dumps(SECRETS))
    record = Path("cli/state/deploy_commands.json")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('{"commands": {"helm:vault/vault": {"order": 0, "kind": "helm", "args": ["helm"]}}}')
    state_file = source / "cli/state/deployment_state.json"
    state_file.write_text(json.dumps(STATE))
    operator = _operator(tmp_path, state_file)
    Path(operator.working_dir).mkdir(parents=True)
    operator._prepare_installer_files()

    target = tmp_path / "fresh"
    target.mkdir()
    monkeypatch.chdir(target)
    plan = restore.build_plan(Path(operator.working_dir), operator.encryption_key, "cli/state/deployment_state.json")
    assert plan.files[Path(".") / command_record.RECORD_FILE] == (source / record).read_bytes()


def test_phase_4_takes_current_vault_values_before_populating(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("secret_operator", "deployers/services/infra_services/1.0_secret_operator.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cls = next(c for c in vars(module).values() if isinstance(c, type) and hasattr(c, "_refresh_secret_file_from_vault"))
    deployer = object.__new__(cls)
    deployer.dry_run, deployer.secret_file, deployer.kube_config, deployer.namespace = False, "f.json", "kc", "vault"
    calls = []
    initialized = [True]
    monkeypatch.setattr(cls, "_vault_initialized", lambda self: initialized[0])
    monkeypatch.setattr(vss, "refresh_from_vault", lambda *a: calls.append(a) or {"changed": 1})
    deployer._refresh_secret_file_from_vault()
    assert calls == [("f.json", "kc", "vault")]

    def unreachable(*a):
        raise RuntimeError("vault sealed")
    monkeypatch.setattr(vss, "refresh_from_vault", unreachable)
    deployer._refresh_secret_file_from_vault()
    initialized[0] = False
    monkeypatch.setattr(vss, "refresh_from_vault", lambda *a: calls.append(a))
    deployer._refresh_secret_file_from_vault()
    initialized[0] = True
    deployer.dry_run = True
    monkeypatch.setattr(vss, "refresh_from_vault", lambda *a: calls.append(a))
    deployer._refresh_secret_file_from_vault()
    assert len(calls) == 1


def test_only_finished_jobs_are_deleted_before_an_upgrade(monkeypatch):
    from utils import helm_utils

    states = {"done": "1//", "failed": "/1/", "running": "//1", "missing": ""}
    deleted = []

    def run(cmd, capture_output=True, text=True):
        name = cmd[cmd.index("job") + 1]
        if "delete" in cmd:
            deleted.append(name)
            return subprocess_result(0, "")
        return subprocess_result(0, states[name])

    def subprocess_result(code, out):
        import subprocess
        return subprocess.CompletedProcess([], code, stdout=out, stderr="")

    monkeypatch.delenv(helm_utils.GENERATE_ONLY_ENV, raising=False)
    monkeypatch.setattr(helm_utils.subprocess, "run", run)
    assert helm_utils.delete_finished_jobs(list(states), "ns", "kc") == ["done", "failed"]
    assert deleted == ["done", "failed"]
