"""Project rename — copy + 3-part rewrite (product decision, Phase 1).

``rename_project_tree`` makes a copy of a project directory and renames
it in exactly three places:

    1. the folder name              ``<root>/<old>`` → ``<root>/<new>``
    2. ``dbt_project.yml``          ``name: <old>`` → ``name: <new>``
    3. ``profiles.yml``             root key ``<old>:`` → ``<new>:``

plus the paired ``dbt_project.yml`` ``profile: <old>`` key, which is
literally the reference to the profiles.yml root key rewritten in (3) —
without it the renamed copy cannot resolve its profile and ``dbt
parse`` fails. Phase 2 additionally rewrites ``DAG_ID`` values that
embed the old name in ``dynamic_dag_config.yml`` and
``dbt_airflow_variables.yml`` (substring replace; skipped when the DAG
ID does not reference the project name). No other cross-file rewrites
(Airflow variable key, ``DBT_PROJECT_NAME``/``DBT_PROJECT_DIRECTORY``)
happen.

``keep_original=False`` (default) is move semantics: the original
directory is removed as part of the same change; ``True`` keeps it as a
copy.

Build artefacts (``target/``, ``logs/``, ``dbt_packages/``, ``.git``)
are not copied — matching ``app.services.ci_sync``'s materialise
ignore list.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from app.services.dbt_mgmt import yaml_edit

# Project names become directory names and (later) git branch names.
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,254}$")

_IGNORE = shutil.ignore_patterns(".git", "target", "logs", "dbt_packages", ".f2d")


class RenameError(ValueError):
    """Invalid rename request (bad name, missing project, traversal)."""


def _checked_child(root: Path, name: str) -> Path:
    """Resolve ``root/name`` and reject anything that is not a direct child."""
    if not SAFE_NAME.match(name):
        raise RenameError(
            f"invalid project name {name!r}: must match {SAFE_NAME.pattern}"
        )
    root = root.resolve()
    target = (root / name).resolve()
    if target.parent != root:
        raise RenameError(f"refusing to operate outside the project root: {name!r}")
    return target


def _rewrite_dag_ids(doc: Any, old: str, new: str) -> list[str]:
    """Rewrite ``DAG_ID`` leaves embedding ``old`` (returns touched ids).

    Walks the whole document; only exact ``DAG_ID`` keys whose value is a
    string containing the old project name are rewritten (substring
    replace), so unrelated DAGs are untouched.
    """
    touched: list[str] = []

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in list(node.items()):
                if key == "DAG_ID" and isinstance(value, str) and old in value:
                    new_value = value.replace(old, new)
                    node[key] = new_value
                    touched.append(value)
                else:
                    _walk(value)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(doc)
    return touched


def rename_project_tree(
    root: Path,
    old: str,
    new: str,
    *,
    keep_original: bool = False,
) -> dict[str, Any]:
    """Copy ``root/old`` to ``root/new`` with the 3-part rename applied.

    Returns ``{"changed_files": [...], "warnings": [...]}``. Raises
    :class:`RenameError` for invalid names / missing source / existing
    target; nothing is written when validation fails.
    """
    if old == new:
        raise RenameError("new name is identical to the current name")

    src = _checked_child(root, old)
    dst = _checked_child(root, new)
    if not src.is_dir():
        raise RenameError(f"project {old!r} not found")
    if dst.exists():
        raise RenameError(f"project {new!r} already exists")

    changed: list[str] = []
    warnings: list[str] = []

    shutil.copytree(src, dst, ignore=_IGNORE)

    # 2. dbt_project.yml — name: (+ the paired profile: reference).
    dbt_project = dst / "dbt_project.yml"
    if dbt_project.is_file():
        raw = dbt_project.read_text(encoding="utf-8")
        doc = yaml_edit.parse(raw)
        if isinstance(doc, dict):
            if doc.get("name") == old:
                yaml_edit.set_path(doc, ["name"], new)
                changed.append("dbt_project.yml:name")
            if doc.get("profile") == old:
                # The profiles.yml root key below is renamed too — this
                # line is that key's reference and must follow it.
                yaml_edit.set_path(doc, ["profile"], new)
                changed.append("dbt_project.yml:profile")
            dbt_project.write_text(yaml_edit.dump(doc, style_raw=raw), encoding="utf-8")
    else:
        warnings.append("dbt_project.yml missing in source project; name not rewritten")

    # 3. profiles.yml — root key (the dbt profile name).
    profiles = dst / "profiles.yml"
    if profiles.is_file():
        raw = profiles.read_text(encoding="utf-8")
        rewritten = yaml_edit.rename_root_key(raw, old, new)
        if rewritten != raw:
            profiles.write_text(rewritten, encoding="utf-8")
            changed.append("profiles.yml:profile-name")
        else:
            warnings.append(
                f"profiles.yml has no top-level {old!r} profile; root key unchanged"
            )
    else:
        warnings.append("profiles.yml missing in source project; profile name not rewritten")

    # 4. Phase 2 — DAG_IDs embedding the old project name follow the
    # rename (dynamic_dag_config.yml per-DAG entries + the DAG_ID
    # parameter of dbt_airflow_variables.yml). Values that do not
    # reference the project name are left untouched ("skip when not
    # derivable").
    for filename in ("dynamic_dag_config.yml", "dbt_airflow_variables.yml"):
        target = dst / filename
        if not target.is_file():
            continue
        raw = target.read_text(encoding="utf-8")
        try:
            doc = yaml_edit.parse(raw)
        except Exception:  # noqa: BLE001 — leave unparsable files alone
            warnings.append(f"{filename} unparsable; DAG_ID not rewritten")
            continue
        rewritten_ids = _rewrite_dag_ids(doc, old, new)
        if rewritten_ids:
            target.write_text(yaml_edit.dump(doc, style_raw=raw), encoding="utf-8")
            changed.extend(f"{filename}:DAG_ID({tid})" for tid in rewritten_ids)

    if not keep_original:
        shutil.rmtree(src)

    return {
        "changed_files": changed,
        "warnings": warnings,
        "source_removed": not keep_original,
    }
