"""InfrastructureDeploymentOperator on the HashiCorp Vault path (no cluster calls)."""
import base64
import json
from types import SimpleNamespace

import pytest

from utils import infrastructure_deployment_operator as ido

VAULT_STRUCTURE = {
    "data-platform-runner": {
        "ci-access-tokens": {"PRIVATE-TOKEN": "gitlab-token", "GITHUB-TOKEN": "github-token"},
    },
}


@pytest.fixture()
def secrets_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("FAST2DEV_SECRETS_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture()
def secret_file(secrets_dir):
    from cli.state import vault_structure_path

    path = vault_structure_path("acme")
    path.write_text(json.dumps(VAULT_STRUCTURE))
    return path


def _operator(**overrides):
    kwargs = dict(
        customer="acme",
        cloud_provider="gcp",
        git_provider="gitlab",
        git_repo_url="https://gitlab.com/acme/deployment-files.git",
        git_access_token="provided-token",
        kube_config_path="/nonexistent/kubeconfig.yaml",
        dry_run=True,
    )
    kwargs.update(overrides)
    return ido.InfrastructureDeploymentOperator(**kwargs)


def test_operator_builds_local_vault_client(secret_file):
    operator = _operator()
    assert isinstance(operator.vault_client, ido.LocalVaultClient)
    assert operator.secret_file == str(secret_file)
    assert operator.vault_client.secret_file == str(secret_file)
    assert operator.vault_client.namespace == "vault"
    assert operator.vault_client.kube_config == "/nonexistent/kubeconfig.yaml"
    assert operator.git_manager.credentials == {"access_token": "provided-token"}


def test_operator_requires_the_secret_file(secrets_dir):
    with pytest.raises(ido.InfrastructureDeploymentError, match="Secret file not found"):
        _operator()


def test_git_token_falls_back_to_the_vault_structure(secret_file):
    operator = _operator(git_access_token=None)
    assert operator.git_access_token == "gitlab-token"
    operator = _operator(git_access_token=None, git_provider=None,
                         git_repo_url="https://github.com/acme/deployment-files.git")
    assert operator.git_provider == "github"
    assert operator.git_access_token == "github-token"


def test_local_vault_client_reads_the_structure_file(secret_file):
    client = _operator().vault_client
    assert client.get_secret(secret_name="PRIVATE-TOKEN",
                             secret_path="/data-platform-runner/ci-access-tokens/") == "gitlab-token"
    with pytest.raises(KeyError):
        client.get_secret(secret_name="PRIVATE-TOKEN", secret_path="/missing/path/")
    with pytest.raises(KeyError):
        client.get_secret(secret_name="MISSING", secret_path="/data-platform-runner/ci-access-tokens/")


def test_save_encryption_key_is_skipped_in_dry_run(secret_file):
    assert _operator().save_encryption_key()["status"] == "dry-run"


def test_save_encryption_key_writes_to_vault(secret_file, monkeypatch):
    operator = _operator(dry_run=False)
    commands, posts, events = [], [], []

    class _PortForward:
        def terminate(self):
            events.append("terminated")

        def wait(self, timeout=None):
            pass

    def fake_popen(cmd, **kwargs):
        commands.append(cmd)
        return _PortForward()

    def fake_run(cmd, **kwargs):
        commands.append(cmd)
        return SimpleNamespace(stdout=base64.b64encode(b"root-token").decode())

    def fake_post(url, headers=None, json=None, timeout=None):
        posts.append((url, headers, json))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": {"version": 1}})

    monkeypatch.setattr(ido.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(ido.subprocess, "run", fake_run)
    monkeypatch.setattr(ido.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ido.requests, "post", fake_post)

    assert operator.save_encryption_key() == {"data": {"version": 1}}
    assert commands[0][:5] == ["kubectl", "port-forward", "vault-0", "-n", "vault"]
    assert commands[1][:6] == ["kubectl", "get", "secret", "vault-init", "-n", "vault"]
    url, headers, payload = posts[0]
    assert url == "http://127.0.0.1:8200/v1/secret/data/infrastructure_value_files_encryption_key"
    assert headers["X-Vault-Token"] == "root-token"
    assert payload == {"data": {"value": operator.encryption_key}}
    assert events == ["terminated"]


def test_backup_mapping_has_no_local_postgresql_values(secret_file):
    mapping = _operator()._get_k8s_data_services_mapping()
    assert mapping["argo_workflows"] == ["values.yaml"]
    assert all("postgresql_values.yaml" not in files for files in mapping.values())


def test_bi_mapping_follows_the_deployed_tool(secret_file):
    mapping = _operator(bi_tool="superset")._get_k8s_data_services_mapping()
    assert "data_analysis/superset" in mapping
    assert "data_analysis/lightdash" not in mapping
    assert "data_analysis/metabase" not in mapping
    assert set(_operator(bi_tool=" Metabase ")._get_k8s_data_services_mapping()) & {
        "data_analysis/superset", "data_analysis/lightdash", "data_analysis/metabase"} == {"data_analysis/metabase"}


@pytest.mark.parametrize("bi_tool", [None, ""])
def test_bi_mapping_keeps_every_tool_when_unknown(secret_file, bi_tool):
    mapping = _operator(bi_tool=bi_tool)._get_k8s_data_services_mapping()
    assert {"data_analysis/superset", "data_analysis/lightdash", "data_analysis/metabase"} <= set(mapping)


def test_bi_mapping_drops_data_analysis_when_none(secret_file):
    mapping = _operator(bi_tool="none")._get_k8s_data_services_mapping()
    assert not {k for k in mapping if k.startswith("data_analysis")}
    assert "data_control_plane" in mapping


def test_source_path_of_bi_tool_uses_data_services_charts(secret_file):
    operator = _operator(bi_tool="lightdash")
    assert operator._get_source_path("data_analysis/lightdash", "values.yaml") == \
        "charts/data_services_charts/data_analysis/lightdash/values.yaml"


def test_core_mapping_has_no_deployment_log(secret_file):
    for provider in ("gcp", "aws", "azure"):
        mapping = _operator(cloud_provider=provider)._get_core_infrastructure_mapping()
        assert all(not f.endswith(".log") for files in mapping.values() for f in files)


def _git(cwd, *args):
    import subprocess
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def test_push_mirrors_the_current_file_set(secret_file, tmp_path, monkeypatch):
    import os
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", str(remote), str(seed))
    _git(seed, "config", "user.email", "t@t")
    _git(seed, "config", "user.name", "t")
    (seed / "stale").mkdir()
    (seed / "stale" / "old.yaml").write_text("old")
    (seed / "README.md").write_text("old readme")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "seed")
    _git(seed, "push", "origin", "main")

    chart = tmp_path / "charts" / "data_services_charts" / "argo_workflows"
    chart.mkdir(parents=True)
    (chart / "values.yaml").write_text("a: 1")
    monkeypatch.chdir(tmp_path)

    operator = _operator()
    work = tmp_path / "work"
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    operator.working_dir = str(work)
    operator.git_manager.working_dir = str(work)

    operator._clear_working_tree()
    operator._copy_template_files()
    operator._prepare_and_encrypt_files(operator._get_infrastructure_mappings())
    assert operator.git_manager.commit_and_push("update") is True

    tracked = set(_git(work, "ls-files").split())
    assert "stale/old.yaml" not in tracked
    assert "k8s-data-platform-services-deployment/argo_workflows/values.yaml" in tracked
    assert {"README.md", ".gitignore", "DR.md", "encrypt_files.py", "decrypt_files.py"} <= tracked
    assert (work / ".gitignore").read_text().split() == [".env", "*.key"]
    assert sorted(set(operator.written_files)) == [
        os.path.join(str(work), "k8s-data-platform-services-deployment/argo_workflows/values.yaml")]

    assert operator.git_manager.commit_and_push("again") is False


def test_clear_working_tree_keeps_git(secret_file, tmp_path):
    operator = _operator()
    work = tmp_path / "w"
    (work / ".git").mkdir(parents=True)
    (work / "a").mkdir()
    (work / "a" / "b.txt").write_text("x")
    (work / "c.txt").write_text("x")
    operator.working_dir = str(work)
    operator.written_files = ["leftover"]
    operator._clear_working_tree()
    assert sorted(p.name for p in work.iterdir()) == [".git"]
    assert operator.written_files == []


def _mirror_repo(tmp_path, monkeypatch, files):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", str(remote), str(seed))
    _git(seed, "config", "user.email", "t@t")
    _git(seed, "config", "user.name", "t")
    for rel, text in files.items():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_text(text)
    _git(seed, "add", "-A")
    _git(seed, "commit", "-m", "seed")
    _git(seed, "push", "origin", "main")
    monkeypatch.chdir(tmp_path)
    operator = _operator(terraform_state="local")
    work = tmp_path / "work"
    _git(tmp_path, "clone", str(remote), str(work))
    _git(work, "config", "user.email", "t@t")
    _git(work, "config", "user.name", "t")
    operator.working_dir = str(work)
    operator.git_manager.working_dir = str(work)
    return operator, work


TFSTATE = "core-infrastructure-deployment/bi-platform/01-create-project/.terraform/acme/01-create-project/terraform.tfstate"
ARGO = "k8s-data-platform-services-deployment/argo_workflows/values.yaml"


def test_missing_expected_files_keep_their_repository_copy(secret_file, tmp_path, monkeypatch):
    operator, work = _mirror_repo(tmp_path, monkeypatch, {
        TFSTATE: "encrypted-state", ARGO: "encrypted-values", "obsolete/old.yaml": "x",
        "installer/acme_vault_structure.json": "encrypted-secrets"})
    mappings = operator._get_infrastructure_mappings()
    assert any(TFSTATE.endswith(f"{d}/{f}") for d, fs in mappings["core_infrastructure"].items() for f in fs)

    operator._clear_working_tree()
    operator._copy_template_files()
    operator._prepare_and_encrypt_files(mappings)
    operator.git_manager.commit_and_push("rerun after local cleanup")

    tracked = set(_git(work, "ls-files").split())
    assert TFSTATE in tracked and (work / TFSTATE).read_text() == "encrypted-state"
    assert (work / ARGO).read_text() == "encrypted-values"
    assert "obsolete/old.yaml" not in tracked
    operator._cleanup()
    assert operator._previous_tree is None


def test_failed_encryption_keeps_the_repository_copy(secret_file, tmp_path, monkeypatch):
    operator, work = _mirror_repo(tmp_path, monkeypatch, {ARGO: "encrypted-values"})
    chart = tmp_path / "charts" / "data_services_charts" / "argo_workflows"
    chart.mkdir(parents=True)
    (chart / "values.yaml").write_text("")
    operator._clear_working_tree()
    operator._prepare_and_encrypt_files(operator._get_infrastructure_mappings())
    assert (work / ARGO).read_text() == "encrypted-values"
    assert operator.written_files == []

    monkeypatch.setattr(ido.Fernet, "encrypt", lambda self, data: (_ for _ in ()).throw(OSError("boom")))
    (chart / "values.yaml").write_text("a: 1")
    operator._clear_working_tree()
    operator._prepare_and_encrypt_files(operator._get_infrastructure_mappings())
    assert (work / ARGO).read_text() == "encrypted-values"


def test_secrets_refresh_failure_keeps_the_repository_copy(secret_file, tmp_path, monkeypatch):
    name = secret_file.name
    operator, work = _mirror_repo(tmp_path, monkeypatch, {f"installer/{name}": "encrypted-secrets"})
    operator.dry_run = False

    def fail(*args, **kwargs):
        raise RuntimeError("vault down")
    monkeypatch.setattr(ido, "refresh_from_vault", fail)
    operator._clear_working_tree()
    operator._refresh_secrets_from_vault()
    operator._prepare_installer_files()
    assert (work / "installer" / name).read_text() == "encrypted-secrets"

    monkeypatch.setattr(ido, "refresh_from_vault", lambda *a, **k: None)
    operator._clear_working_tree()
    operator._refresh_secrets_from_vault()
    operator._prepare_installer_files()
    assert (work / "installer" / name).read_text() != "encrypted-secrets"
