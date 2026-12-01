"""Keep the local vault structure file in step with the platform Vault.

Vault is the source of truth once the platform runs: jobs rotate tokens and write new keys
there (for example the DataHub post-deploy job). Before the structure file is backed up,
its values are refreshed from Vault. Values are never printed or logged.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import subprocess

logger = logging.getLogger(__name__)

VAULT_POD = "vault-0"


def _leaf_groups(node: dict, path: str = "") -> dict[str, dict]:
    groups: dict[str, dict] = {}
    if isinstance(node, dict):
        if node and all(not isinstance(v, dict) for v in node.values()):
            groups[path] = node
        for key, value in node.items():
            if isinstance(value, dict):
                groups.update(_leaf_groups(value, f"{path}/{key}" if path else key))
    return groups


def _kubectl(kubeconfig: str | None) -> list[str]:
    return ["kubectl", "--kubeconfig", kubeconfig] if kubeconfig else ["kubectl"]


def root_token(kubeconfig: str | None, namespace: str = "vault") -> str:
    result = subprocess.run(
        [*_kubectl(kubeconfig), "-n", namespace, "get", "secret", "vault-init", "-o", "jsonpath={.data.root-token}"],
        capture_output=True, text=True, check=True,
    )
    return base64.b64decode(result.stdout).decode()


def read_paths(paths: list[str], kubeconfig: str | None, namespace: str = "vault") -> dict[str, dict]:
    """Read KV v2 paths under ``secret/`` in one exec; the token is passed on stdin."""
    script = ('read -r T; export VAULT_TOKEN="$T"; while read -r p; do printf "%s\\t" "$p"; '
              'vault kv get -format=json "secret/$p" 2>/dev/null | tr -d "\\n" || true; echo; done')
    result = subprocess.run(
        [*_kubectl(kubeconfig), "-n", namespace, "exec", "-i", VAULT_POD, "--", "sh", "-c", script],
        input=root_token(kubeconfig, namespace) + "\n" + "\n".join(paths) + "\n",
        capture_output=True, text=True,
    )
    found: dict[str, dict] = {}
    for line in result.stdout.splitlines():
        path, _, body = line.partition("\t")
        if body.strip():
            try:
                found[path] = json.loads(body)["data"]["data"]
            except (ValueError, KeyError):
                continue
    return found


def refresh_from_vault(structure_file: str, kubeconfig: str | None, namespace: str = "vault") -> dict[str, int]:
    """Overwrite file values with the Vault values for every path Vault has. Returns counts only."""
    with open(structure_file) as f:
        document = json.load(f)
    groups = _leaf_groups(document)
    remote = read_paths(list(groups), kubeconfig, namespace)
    changed = added = 0
    for path, local in groups.items():
        values = remote.get(path)
        if values is None:
            continue
        for key, value in values.items():
            if key not in local:
                added += 1
            elif str(local[key]) != str(value):
                changed += 1
            else:
                continue
            local[key] = value
    if changed or added:
        tmp = structure_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(document, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, structure_file)
    stats = {"paths": len(groups), "in_vault": len(remote), "changed": changed, "added": added}
    logger.info("Secrets file refreshed from Vault: %s", stats)
    return stats


def read_encryption_key(kubeconfig: str | None, namespace: str = "vault",
                        path: str = "infrastructure_value_files_encryption_key") -> str | None:
    """The deployment-files key phase 6 stored in Vault, or None."""
    return (read_paths([path], kubeconfig, namespace).get(path) or {}).get("value")
