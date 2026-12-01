"""Registry of the per-project dbt config files the manage UI edits.

Phase 1 exposes the 8 files the platform generates/reads per project:

    dbt_project.yml · dbt-bouncer.yml · dynamic_dag_config.yml
    packages.yml · profiles.yml · yamllint-config.yaml
    dbt_airflow_variables.yml · .sqlfluff

Every lookup goes through :func:`resolve` so the legacy filename
aliases (``k8s_dbt_airflow_variables.yml`` / ``variables.yml``,
``dbt_packages.yml``/``dbt_profiles.yml`` as rendered by
``app.services.dbt_init.renderer``) resolve to the one real file on
disk instead of the bogus ``variables.yml`` the old manager edited.

Secret handling (v1 policy): credential values are **masked on read and
rejected on write** — the UI never displays and never changes them.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.services.dbt_mgmt import yaml_edit

MASK = "***MASKED***"

# A leaf is secret when its key carries a credential-ish name. Substring
# match on the lowercased key: covers keyfile, keyfile_json, password,
# token, client_secret, private_key, private_key_passphrase, ...
_SECRET_KEY_RE = re.compile(
    r"(password|passwd|secret|token|keyfile|private_key|api_key|access_key)"
)


@dataclass(frozen=True)
class FileSpec:
    file_id: str
    filename: str
    aliases: tuple[str, ...] = ()
    kind: str = "yaml"  # "yaml" | "ini"
    has_secrets: bool = False
    description: str = ""


SPECS: tuple[FileSpec, ...] = (
    FileSpec(
        "dbt_project",
        "dbt_project.yml",
        kind="yaml",
        description="Project name, version, profile, model paths, vars and +meta flags",
    ),
    FileSpec(
        "dbt_bouncer",
        "dbt-bouncer.yml",
        kind="yaml",
        description="dbt-bouncer manifest checks (documentation coverage, unique tests)",
    ),
    FileSpec(
        "dynamic_dag_config",
        "dynamic_dag_config.yml",
        kind="yaml",
        description="Airflow DAG generation — per-DAG schedule, tags and feature flags",
    ),
    FileSpec(
        "packages",
        "packages.yml",
        aliases=("dbt_packages.yml",),
        kind="yaml",
        description="dbt package dependencies",
    ),
    FileSpec(
        "profiles",
        "profiles.yml",
        aliases=("dbt_profiles.yml",),
        kind="yaml",
        has_secrets=True,
        description="Connection profiles (credential fields are masked and read-only)",
    ),
    FileSpec(
        "yamllint_config",
        "yamllint-config.yaml",
        kind="yaml",
        description="yamllint rules used by the CI validation step",
    ),
    FileSpec(
        "dbt_airflow_variables",
        "dbt_airflow_variables.yml",
        aliases=("k8s_dbt_airflow_variables.yml", "variables.yml"),
        kind="yaml",
        description="Airflow DAG variables — schedule, tags, feature flags, IDs",
    ),
    FileSpec(
        "sqlfluff",
        ".sqlfluff",
        kind="ini",
        description="SQL lint rules for dbtf lint (SQLFluff-compatible INI, not YAML)",
    ),
)

_BY_ID: dict[str, FileSpec] = {s.file_id: s for s in SPECS}


class UnknownFileError(KeyError):
    pass


def spec(file_id: str) -> FileSpec:
    try:
        return _BY_ID[file_id]
    except KeyError as exc:
        raise UnknownFileError(file_id) from exc


def resolve(project_dir: Path, file_id: str) -> Path | None:
    """Return the on-disk path for ``file_id`` (canonical name first)."""
    s = spec(file_id)
    for name in (s.filename, *s.aliases):
        candidate = project_dir / name
        if candidate.is_file():
            return candidate
    return None


def content_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Secret detection + masking
# ---------------------------------------------------------------------------


def is_secret_key(key: Any) -> bool:
    return isinstance(key, str) and bool(_SECRET_KEY_RE.search(key.lower()))


def secret_paths(doc: Any, prefix: list[Any] | None = None) -> list[list[Any]]:
    """All paths (as segment lists) whose key looks like a credential."""
    prefix = prefix or []
    out: list[list[Any]] = []
    if isinstance(doc, dict):
        for key, value in doc.items():
            here = [*prefix, key]
            if is_secret_key(key):
                out.append(here)
            else:
                out.extend(secret_paths(value, here))
    elif isinstance(doc, list):
        for i, value in enumerate(doc):
            out.extend(secret_paths(value, [*prefix, i]))
    return out


def path_is_secret(path: list[Any]) -> bool:
    """A path is secret when its LEAF key looks like a credential.

    Only the final segment counts: intermediate names such as the
    Airflow variable key ``BASH_SECRETS_DBT_PRJ_<project>`` (the root of
    ``dbt_airflow_variables.yml``) mention "secret" but hold parameters,
    not credentials.
    """
    return bool(path) and is_secret_key(path[-1])


_VALUE_RE = re.compile(
    r"^(?P<indent>\s*(?:-\s+)?)(?P<key>[A-Za-z0-9_.\-\"']+)\s*:\s*(?P<value>.*)$"
)


def mask_raw(raw: str) -> tuple[str, int]:
    """Mask credential values in raw YAML text, comments/layout intact.

    Single-line ``key: value`` secrets have the value replaced; block
    scalars (``key: |``) have their content lines replaced. Returns the
    masked text and the number of masked values.
    """
    out: list[str] = []
    masked = 0
    in_secret_block = False
    block_indent = 0
    for line in raw.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        if in_secret_block:
            indent = len(stripped) - len(stripped.lstrip())
            if stripped.strip() and indent > block_indent:
                newline = "\n" if line.endswith("\n") else ""
                out.append(f"{stripped[:indent]}{MASK}{newline}")
                masked += 1
                continue
            in_secret_block = False
        m = _VALUE_RE.match(stripped)
        if m and is_secret_key(m.group("key").strip("\"'")):
            value = m.group("value").strip()
            newline = "\n" if line.endswith("\n") else ""
            if value in ("", "|", ">", "|-", ">-", "|+", ">+"):
                # Block scalar (or empty): mask the body lines instead.
                out.append(line)
                in_secret_block = True
                block_indent = len(m.group("indent"))
                continue
            out.append(f"{m.group('indent')}{m.group('key')}: {MASK}{newline}")
            masked += 1
            continue
        out.append(line)
    return "".join(out), masked


def mask_document(doc: Any) -> tuple[Any, list[dict[str, Any]]]:
    """Return (masked copy of parsed doc, list of secret markers)."""
    import copy

    masked_doc = copy.deepcopy(doc)
    markers: list[dict[str, Any]] = []
    for path in secret_paths(doc):
        node = masked_doc
        for seg in path[:-1]:
            node = node[seg]
        last = path[-1]
        # Mask the whole node — including mappings/sequences under a
        # credential key (e.g. keyfile_json as a block), never their
        # leaves.
        node[last] = MASK
        markers.append({"path": path, "masked": True})
    return masked_doc, markers


@dataclass
class FileView:
    """Everything the SPA needs to render one config file safely."""

    file_id: str
    filename: str
    present: bool
    kind: str
    description: str
    raw: str | None = None
    parsed: Any = None
    sha: str | None = None
    has_secrets: bool = False
    secrets: list[dict[str, Any]] = field(default_factory=list)
    raw_is_masked: bool = False
    editable: bool = True
    form: str | None = None  # structured form id (see FORM_FOR) | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "filename": self.filename,
            "present": self.present,
            "kind": self.kind,
            "description": self.description,
            "raw": self.raw,
            "parsed": self.parsed,
            "sha": self.sha,
            "has_secrets": self.has_secrets,
            "secrets": self.secrets,
            "raw_is_masked": self.raw_is_masked,
            "editable": self.editable,
            "form": self.form,
        }


FORM_FOR: dict[str, str] = {
    "dbt_project": "dbt_project",
    "dbt_bouncer": "bouncer",
    "dynamic_dag_config": "dags",
    "packages": "packages",
    "profiles": "profiles",
    "yamllint_config": "yamllint",
    "dbt_airflow_variables": "params",
    "sqlfluff": "sqlfluff",
}


def mask_diff_lines(lines: list[str]) -> list[str]:
    """Mask credential values inside unified-diff lines.

    ``+``/``-``/context lines carrying a ``key: value`` pair whose key
    looks like a credential have their value replaced with ``MASK``, so
    secret rotations stay *visible* as a change without ever leaking the
    value into the diff (or the audit trail that stores it).
    """
    out: list[str] = []
    for line in lines:
        prefix_len = 0
        for p in ("+++", "---", "@@", "+", "-", " "):
            if line.startswith(p):
                prefix_len = len(p)
                break
        body = line[prefix_len:]
        m = _VALUE_RE.match(body)
        if m and is_secret_key(m.group("key").strip("\"'")):
            value = m.group("value").strip()
            if value and value not in ("|", ">", "|-", ">-", "|+", ">+"):
                out.append(
                    f"{line[:prefix_len]}{m.group('indent')}"
                    f"{m.group('key')}: {MASK}"
                )
                continue
        out.append(line)
    return out


def read_file(project_dir: Path, file_id: str) -> FileView:
    """Read one config file with secret masking applied."""
    s = spec(file_id)
    path = resolve(project_dir, file_id)
    form = FORM_FOR.get(file_id)
    if path is None:
        return FileView(
            file_id=file_id,
            filename=s.filename,
            present=False,
            kind=s.kind,
            description=s.description,
            has_secrets=s.has_secrets,
            editable=s.kind == "yaml",
            form=form,
        )
    raw = path.read_text(encoding="utf-8")
    sha = content_sha(raw)
    if s.kind != "yaml":
        return FileView(
            file_id=file_id,
            filename=path.name,
            present=True,
            kind=s.kind,
            description=s.description,
            raw=raw,
            sha=sha,
            has_secrets=False,
            editable=True,
            form=form,
        )
    parsed = yaml_edit.parse(raw)
    if s.has_secrets:
        raw_masked, _ = mask_raw(raw)
        parsed_masked, markers = mask_document(parsed)
        return FileView(
            file_id=file_id,
            filename=path.name,
            present=True,
            kind=s.kind,
            description=s.description,
            raw=raw_masked,
            parsed=parsed_masked,
            sha=sha,
            has_secrets=True,
            secrets=markers,
            raw_is_masked=True,
            # Phase 2: credential files are editable through the tri-state
            # secret controls (keep / replace / clear) — values are never
            # displayed and replacements are write-only.
            editable=True,
            form=form,
        )
    return FileView(
        file_id=file_id,
        filename=path.name,
        present=True,
        kind=s.kind,
        description=s.description,
        raw=raw,
        parsed=parsed,
        sha=sha,
        has_secrets=False,
        editable=True,
        form=form,
    )
