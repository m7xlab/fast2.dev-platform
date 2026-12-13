"""``fast2dev-bi``: validate or deploy one dbt project's metadata into the configured BI tool."""
from __future__ import annotations

import os
import sys
from functools import wraps
from pathlib import Path

import click

from . import __version__, lightdash
from .dbt import prepare_project
from .metabase.sync import sync as metabase_sync
from .project import load
from .superset.sync import sync as superset_sync
from .util import BIError, error, info, ok, section

SUPPORTED = ("lightdash", "superset", "metabase")


def handled(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BIError as exc:
            error(str(exc))
            sys.exit(1)

    return wrapper


def platform() -> str:
    return os.environ.get("DATA_ANALYSIS_PLATFORM", "").strip().lower()


@click.command()
@click.version_option(__version__)
@click.option("--mode", type=click.Choice(["validate", "deploy"]), required=True)
@click.option("--project-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), required=True)
@handled
def main(mode: str, project_dir: Path) -> None:
    """Push dbt metadata of one project into DATA_ANALYSIS_PLATFORM."""
    bi = platform()
    if not bi or bi == "none":
        info(f"DATA_ANALYSIS_PLATFORM is {bi or 'not set'}; nothing to do")
        return
    if bi not in SUPPORTED:
        raise BIError(f"unsupported DATA_ANALYSIS_PLATFORM: {bi}")

    project = load(project_dir)
    project.export_project_env()
    if not project.analysis_enabled():
        info(f"DATA_ANALYSIS_PROJECT is disabled for {project.dbt_project_name()}; skipping {bi} sync")
        return

    section(f"BI {mode}  ·  {bi}")
    info(f"project  {project.dbt_project_name()}  ·  warehouse {os.environ.get('DATA_WAREHOUSE_PLATFORM', '')}")
    prepare_project(project)

    if mode == "validate" and bi != "lightdash":
        project.compile()
        ok(f"{bi} metadata compiled; it is pushed on the main branch")
        return

    if bi == "lightdash":
        lightdash.sync(project, mode)
    elif bi == "superset":
        superset_sync(project)
    else:
        metabase_sync(project)
    ok(f"{bi} {mode} finished")
