"""Lightdash CLI wrapper. The npm CLI is still required; we just stop piping stdin hacks."""
from __future__ import annotations

import os
from pathlib import Path

import yaml

from .project import Project
from .util import info, require_env, run, slugify, strip_jinja

_EXCLUDE = ("--exclude", "package:f2dq")


def preview_name(project_name: str, branch: str) -> str:
    return slugify(f"{project_name}_{branch.lower()}")


def _config_path() -> Path:
    home = Path(os.environ.get("HOME") or Path.home())
    return home / ".config" / "lightdash" / "config.yaml"


def write_config() -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    if path.exists():
        data = yaml.safe_load(path.read_text()) or {}
    answers = data.get("answers") or {}
    answers["permissionToStoreWarehouseCredentials"] = True
    data["answers"] = answers
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def _login(url: str, token: str, cwd: Path) -> None:
    # The CLI still asks a yes/no after --token; a single newline confirms.
    run(["lightdash", "login", url, "--token", token], cwd=cwd, input_text="\n")


def _with_plain_profiles(project: Project):
    """Lightdash renders profiles.yml without dbt's Jinja context."""
    original = project.profiles_path.read_text()
    stripped = strip_jinja(original)
    if stripped != original:
        project.profiles_path.write_text(stripped)
        info("stripped Jinja from profiles.yml for the Lightdash CLI")
    return original


def sync(project: Project, mode: str) -> None:
    creds = require_env("LIGHTDASH_URL", "LIGHTDASH_API_KEY")
    write_config()
    original = _with_plain_profiles(project)
    try:
        _login(creds["LIGHTDASH_URL"], creds["LIGHTDASH_API_KEY"], project.path)
        if project.create_bi_project():
            os.environ.pop("LIGHTDASH_PROJECT", None)
            if mode == "validate":
                name = preview_name(project.dbt_project_name(), os.environ.get("GIT_BRANCH", "main"))
                info(f"Lightdash preview {name}")
                try:
                    run(
                        ["lightdash", "start-preview", "--name", name, "--profiles-dir", ".", *_EXCLUDE, "--no-version-check"],
                        cwd=project.path,
                        input_text="\n",
                    )
                finally:
                    run(["lightdash", "stop-preview", "--name", name], cwd=project.path, check=False)
            else:
                info(f"Lightdash create project {project.dbt_project_name()}")
                project.run_empty()
                run(
                    ["lightdash", "deploy", "--create", project.dbt_project_name(), "--profiles-dir", ".", *_EXCLUDE],
                    cwd=project.path,
                    input_text="\n\n",
                )
        else:
            os.environ["LIGHTDASH_PROJECT"] = project.analysis_project()
            if mode == "validate":
                run(
                    ["lightdash", "validate", "--only", "tables", "--profiles-dir", ".", *_EXCLUDE],
                    cwd=project.path,
                )
            else:
                run(
                    ["lightdash", "deploy", "--profiles-dir", ".", *_EXCLUDE],
                    cwd=project.path,
                )
    finally:
        project.profiles_path.write_text(original)
