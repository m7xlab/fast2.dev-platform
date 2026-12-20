"""Restore a deployment from its encrypted deployment-files repository (``--from-repo``).

Phase 6 encrypts every generated file (Terraform inputs, Helm values, realm, the secrets
file and the installer state) and pushes it to the deployment repository. This module
clones that repository, decrypts it and puts every file back where the installer expects
it, so phases, upgrades or another phase 6 can run from a fresh machine.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from cli.state import vault_structure_path
from utils import git_auth

ROOT_FOLDERS = {
    "core-infrastructure-deployment": "core_infrastructure",
    "k8s-infrastructure-services-deployment": "k8s_core_services",
    "k8s-data-platform-services-deployment": "k8s_data_services",
}
INSTALLER_FOLDER = "installer"
STATE_FILE_NAME = "deployment_state.json"
STRUCTURE_SUFFIX = "_customer_vault_structure.json"
SKIPPED_NAMES = {"README.md", "DR.md", "encrypt_files.py", "decrypt_files.py", ".gitignore"}
PRIVATE_FILES = (STRUCTURE_SUFFIX, STATE_FILE_NAME, "sa_key.txt", "kubeconfig", "_realm.json")


class RestoreError(RuntimeError):
    pass


@dataclass
class RestorePlan:
    customer: str
    cloud_provider: str
    files: dict[Path, bytes] = field(default_factory=dict)
    undecryptable: list[str] = field(default_factory=list)

    def existing(self) -> list[Path]:
        return sorted(p for p in self.files if p.exists())


def clone(repo_url: str, target: Path, access_token: str | None = None) -> None:
    env = None
    url = repo_url
    if access_token:
        url = git_auth.https_url(repo_url)
        env = git_auth.token_env(url, access_token, git_auth.detect_provider(url))
    result = subprocess.run(["git", "clone", "--depth", "1", url, str(target)], capture_output=True, text=True, env=env)
    if result.returncode != 0:
        message = git_auth.redact(result.stderr, access_token)
        raise RestoreError(f"git clone failed: {message.strip()[:300]}")


def _source_resolver(customer: str, cloud_provider: str, terraform_state: str = "remote"):
    from utils.infrastructure_deployment_operator import InfrastructureDeploymentOperator as Operator

    operator = object.__new__(Operator)
    operator.customer = customer
    operator.cloud_provider = cloud_provider
    operator.terraform_state = terraform_state
    return operator._get_source_path


def _decrypt(fernet: Fernet, path: Path) -> bytes | None:
    try:
        return fernet.decrypt(path.read_bytes())
    except InvalidToken:
        return None


def build_plan(repo_dir: Path, key: str, state_file: str, root: Path = Path(".")) -> RestorePlan:
    """Decrypt the repository in memory and work out where every file goes. Writes nothing."""
    try:
        fernet = Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise RestoreError("The encryption key is not a valid Fernet key") from exc

    installer = repo_dir / INSTALLER_FOLDER
    structures = sorted(installer.glob(f"*{STRUCTURE_SUFFIX}")) if installer.is_dir() else []
    if not structures:
        raise RestoreError("The repository has no installer/ secrets file; run phase 6 with this installer version first")
    customer = structures[0].name[: -len(STRUCTURE_SUFFIX)]

    secrets = _decrypt(fernet, structures[0])
    if secrets is None:
        raise RestoreError("The key does not decrypt this repository (wrong or older key)")

    cloud_provider, terraform_state = "gcp", "remote"
    state_bytes = None
    if (installer / STATE_FILE_NAME).exists():
        state_bytes = _decrypt(fernet, installer / STATE_FILE_NAME)
        if state_bytes is not None:
            config = json.loads(state_bytes).get("config", {})
            cloud_provider = config.get("cloud_provider") or cloud_provider
            terraform_state = config.get("gcp_terraform_state") or terraform_state

    plan = RestorePlan(customer=customer, cloud_provider=cloud_provider)
    plan.files[Path(vault_structure_path(customer))] = secrets
    if state_bytes is not None:
        plan.files[root / state_file] = state_bytes
    from cli.command_record import RECORD_FILE
    if (installer / RECORD_FILE.name).exists():
        commands = _decrypt(fernet, installer / RECORD_FILE.name)
        if commands is not None:
            plan.files[root / RECORD_FILE] = commands

    source_path = _source_resolver(customer, cloud_provider, terraform_state)
    for folder in ROOT_FOLDERS:
        base = repo_dir / folder
        if not base.is_dir():
            continue
        for current, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d != ".git"]
            for name in files:
                if name in SKIPPED_NAMES:
                    continue
                encrypted = Path(current) / name
                directory = os.path.relpath(current, base)
                content = _decrypt(fernet, encrypted)
                if content is None:
                    plan.undecryptable.append(str(encrypted.relative_to(repo_dir)))
                    continue
                plan.files[root / source_path(directory, name)] = content
    return plan


def write_plan(plan: RestorePlan) -> list[Path]:
    written = []
    for path, content in sorted(plan.files.items()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        if path.name.endswith(PRIVATE_FILES):
            os.chmod(path, 0o600)
        written.append(path)
    return written


def resolve_key(key_file: str | None, kubeconfig: str | None) -> str | None:
    """--key-file, then FAST2DEV_DEPLOYMENT_KEY, then the key phase 6 stored in Vault."""
    if key_file:
        return Path(key_file).read_text().strip()
    if os.environ.get("FAST2DEV_DEPLOYMENT_KEY"):
        return os.environ["FAST2DEV_DEPLOYMENT_KEY"].strip()
    if kubeconfig:
        from utils.vault_structure_sync import read_encryption_key

        try:
            return read_encryption_key(kubeconfig)
        except Exception:  # noqa: BLE001
            return None
    return None


def restore_from_repo(repo_url: str, key: str, state_file: str, access_token: str | None = None,
                      confirm=lambda existing: False, echo=print) -> RestorePlan:
    work = Path(tempfile.mkdtemp(prefix="fast2dev-restore-"))
    try:
        clone(repo_url, work / "repo", access_token)
        plan = build_plan(work / "repo", key, state_file)
        existing = plan.existing()
        if existing and not confirm(existing):
            raise RestoreError(f"{len(existing)} files already exist locally; nothing was written")
        written = write_plan(plan)
        echo(f"Restored {len(written)} files for customer '{plan.customer}' ({plan.cloud_provider})")
        if plan.undecryptable:
            echo(f"{len(plan.undecryptable)} files in the repository use another key and were skipped:")
            for name in plan.undecryptable:
                echo(f"  - {name}")
        return plan
    finally:
        shutil.rmtree(work, ignore_errors=True)


__all__ = ["RestoreError", "RestorePlan", "build_plan", "clone", "resolve_key", "restore_from_repo", "write_plan"]
