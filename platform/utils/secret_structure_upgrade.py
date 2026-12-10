"""Add secrets that newer templates define to an existing vault structure file.

Existing leaves are never changed. Missing leaves are generated the same way a fresh
install generates them. Leaves that only an install answer can fill (SMTP, warehouse
credentials, service account keys) take that answer when given and are stored as EMPTY
otherwise. Only counts and paths are reported, never values.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from utils.customer_secret_manager_operations import CustomerSecretManager

logger = logging.getLogger(__name__)

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates/secret_structure_template/customer_vault_structure.json"

_CONFIG_KEYS = {
    "user_email": ("user_email",),
    "customer": ("customer",),
    "domain_name": ("domain_name",),
    "cloud_provider": ("cloud_provider",),
    "project_id": ("gcp_project_id", "secrets_project_id", "project_id"),
    "region": ("project_region",),
}


INSTALL_INPUTS = {
    "smtp_host": "smtp_host",
    "smtp_port": "smtp_port",
    "smtp_username": "smtp_username",
    "smtp_password": "smtp_password",
    "git_provider_access_token": "git_provider_access_token",
    "bigquery_project_id": "bigquery_project_id",
    "bigquery_region": "bigquery_region",
    "data_platform_gcp_sa_email": "data_platform_sa_json",
    "data_platform_gcp_sa_secret": "data_platform_sa_json",
    "data_analysis_gcp_sa_email": "data_analysis_sa_json",
    "data_analysis_gcp_sa_secret": "data_analysis_sa_json",
    "data_streaming_gcp_sa_email": "data_streaming_sa_json",
    "data_streaming_gcp_sa_secret": "data_streaming_sa_json",
    "redshift_host": "redshift_host",
    "redshift_database": "redshift_database",
    "redshift_user": "redshift_user",
    "redshift_password": "redshift_password",
    "snowflake_account": "snowflake_account",
    "snowflake_user": "snowflake_user",
    "snowflake_password": "snowflake_password",
    "snowflake_warehouse": "snowflake_warehouse",
    "snowflake_database": "snowflake_database",
    "fabric_server": "fabric_server",
    "fabric_database": "fabric_database",
    "fabric_user": "fabric_user",
    "fabric_password": "fabric_password",
    "motherduck_token": "motherduck_token",
    "motherduck_database": "motherduck_database",
    "aws_access_key_id": "aws_access_key_id",
    "aws_secret_access_key": "aws_secret_access_key",
    "runner_registration_token": "runner_registration_token",
}


def _is_leaf_group(node) -> bool:
    return isinstance(node, dict) and all(isinstance(v, str) or v is None for v in node.values())


def missing_template(template: dict, existing: dict) -> dict:
    """Return the part of ``template`` whose leaves are absent from ``existing``."""
    pruned: dict = {}
    for key, value in template.items():
        current = existing.get(key) if isinstance(existing, dict) else None
        if _is_leaf_group(value):
            have = current if isinstance(current, dict) else {}
            new = {k: v for k, v in value.items() if k not in have}
            if new:
                pruned[key] = new
        elif isinstance(value, dict):
            sub = missing_template(value, current if isinstance(current, dict) else {})
            if sub:
                pruned[key] = sub
    return pruned


def _flatten(node: dict, path: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in node.items():
        full = f"{path}/{key}" if path else key
        if isinstance(value, dict):
            flat.update(_flatten(value, full))
        else:
            flat[full] = value
    return flat


def _load(path) -> dict:
    with open(path) as f:
        return json.load(f)


def _unflatten(flat: dict) -> dict:
    tree: dict = {}
    for path, value in flat.items():
        *parents, key = path.split("/")
        cursor = tree
        for part in parents:
            cursor = cursor.setdefault(part, {})
        cursor[key] = value
    return tree


def _empty_install_leaves(template: dict, existing: dict, answers: dict | None = None) -> dict:
    """Template leaves for install answers that ``existing`` still holds as EMPTY."""
    have = _flatten(existing)
    return {path: value for path, value in _flatten(template).items()
            if value in INSTALL_INPUTS and have.get(path) == "EMPTY"
            and (answers is None or answers.get(INSTALL_INPUTS[value]))}


def needed_install_inputs(structure_file: str | os.PathLike,
                          template_file: str | os.PathLike = TEMPLATE_PATH) -> list[str]:
    """Answer keys a fresh install would ask for to fill the leaves the upgrade adds."""
    template, existing = _load(template_file), _load(structure_file)
    leaves = _flatten(missing_template(template, existing)) | _empty_install_leaves(template, existing)
    return sorted({INSTALL_INPUTS[v] for v in leaves.values() if v in INSTALL_INPUTS})


def empty_leaves(structure_file: str | os.PathLike, paths: list[str]) -> list[str]:
    """Those of ``paths`` whose value in ``structure_file`` is EMPTY."""
    flat = _flatten(_load(structure_file))
    return [p for p in paths if flat.get(p) in (None, "", "EMPTY")]


class _TemplateSecretFiller(CustomerSecretManager):
    """Generator for missing leaves; unknown install inputs resolve to None (stored as EMPTY)."""

    def __new__(cls, *args, **kwargs):
        return object.__new__(cls)

    def __init__(self, config: dict, existing: dict):
        self._initialized = True
        self.logger = logger
        self.dry_run = False
        for attr, keys in _CONFIG_KEYS.items():
            setattr(self, attr, next((config[k] for k in keys if config.get(k)), None))
        self.default_git_user_email = f"{self.customer}@{self.domain_name}"
        self.secrets_cache = _flatten(existing)

    def apply_answers(self, answers: dict) -> None:
        answers = {k: v for k, v in (answers or {}).items() if v not in (None, "")}
        self.data_warehouse_platform = "bigquery" if any(k.endswith("_sa_json") for k in answers) else None
        for key, value in answers.items():
            setattr(self, key, value)
        self._initialize_optional_parameters(answers)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return None


def add_missing_secrets(structure_file: str | os.PathLike, config: dict,
                        template_file: str | os.PathLike = TEMPLATE_PATH,
                        answers: dict | None = None) -> list[str]:
    """Merge missing template leaves into ``structure_file``. Returns the added leaf paths."""
    with open(template_file) as f:
        template = json.load(f)
    with open(structure_file) as f:
        existing = json.load(f)

    leaves = _flatten(missing_template(template, existing)) | _empty_install_leaves(template, existing, answers or {})
    pruned = _unflatten(leaves)
    if not pruned:
        return []

    filler = _TemplateSecretFiller(config, existing)
    filler.apply_answers(answers)
    output = json.loads(json.dumps(existing))

    def sink(path, secret_key, secret_value):
        if secret_value == "None":
            secret_value = None
        return filler._collect_secret_for_file(output, path, secret_key, secret_value, existing=existing)

    filler.parse_and_import_secrets(pruned, sink=sink)

    fd = os.open(str(structure_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(output, f, indent=4)

    added = sorted(_flatten(pruned))
    logger.info("Added %d new secret entries from the template", len(added))
    return added
