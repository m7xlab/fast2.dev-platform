"""Main-branch follow-ups: incremental refresh, DataHub ingest, console sync."""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import requests

from . import e2e_settings, warehouse
from .project import DBT_QUALITY_EXCLUDE, Project
from .util import CIError, as_bool, info, require_env, run, section

RECIPES = Path(__file__).parent / "governance" / "recipes"


def refresh_incremental(project: Project, previous_commit: str) -> None:
    """Full-refresh incremental models whose SQL changed since ``previous_commit``."""
    warehouse.prepare()
    section(f"incremental refresh {project.name}")
    if not e2e_settings.force_quality(project, {}):
        project.drop_quality_packages()
    script = project.path / "model_incremental_refresh.sh"
    shutil.copy2("/usr/app/dbt/model_incremental_refresh.sh", script)
    try:
        run(["bash", str(script), "--previous-commit", previous_commit], cwd=project.path,
            env={"DBT_PROFILES_DIR": str(project.path)})
    finally:
        script.unlink(missing_ok=True)


def datahub_ingest(project: Project) -> None:
    _, values = project.load_vars()
    if not as_bool(values.get("DATAHUB_ENABLED")):
        info(f"{project.name}: DATAHUB_ENABLED is not true, skipping DataHub ingest")
        return
    require_env("DATAHUB_GMS_URL")
    dwh = warehouse.prepare()
    provider = (os.environ.get("GIT_PROVIDER") or "github").lower()
    recipe = RECIPES / dwh / f"{'gitlab' if provider == 'gitlab' else 'github'}.yml"
    section(f"DataHub ingest {project.name} ({recipe.parent.name}/{recipe.name})")
    project.drop_quality_packages()
    project.deps()
    project.dbt("docs", "generate", "--exclude", *DBT_QUALITY_EXCLUDE, "--quiet")
    env = {
        "DBT_PROJECT_ROOT": str(project.path),
        "DBT_PROJECT_NAME": str(values.get("DBT_PROJECT_NAME") or project.name),
        "PROJECT_LEVEL": str(values.get("PROJECT_LEVEL") or "PROD"),
        "DATAHUB_ENV": str(values.get("DATAHUB_ENV") or "PROD"),
        "GIT_REPO_URL": os.environ.get("GIT_REPO_URL", "").removesuffix(".git"),
        "GIT_BRANCH_MAIN": os.environ.get("GIT_BRANCH_MAIN", "main"),
    }
    run(["datahub", "ingest", "-c", str(recipe)], cwd=project.path, env=env)


def _console_token() -> str:
    env = require_env("CONSOLE_OIDC_TOKEN_URL", "CONSOLE_CI_CLIENT_ID", "CONSOLE_CI_CLIENT_SECRET")
    resp = requests.post(
        env["CONSOLE_OIDC_TOKEN_URL"],
        data={"grant_type": "client_credentials", "client_id": env["CONSOLE_CI_CLIENT_ID"],
              "client_secret": env["CONSOLE_CI_CLIENT_SECRET"]},
        timeout=30,
    )
    if resp.status_code != 200:
        raise CIError(f"console token request failed ({resp.status_code}): {resp.text[:200]}")
    return resp.json()["access_token"]


def console_sync(project: Project, revision: str, branch: str) -> None:
    """Ask the control plane to pull the project at ``revision`` and rebuild catalog + quality."""
    base = require_env("CONSOLE_API_URL")["CONSOLE_API_URL"].rstrip("/")
    token = _console_token()
    url = f"{base}/api/ci/projects/{project.name}/sync"
    for attempt in range(1, 4):
        try:
            resp = requests.post(url, json={"revision": revision, "branch": branch},
                                 headers={"Authorization": f"Bearer {token}"}, timeout=120)
        except requests.RequestException as exc:
            if attempt == 3:
                raise CIError(f"console sync failed: {exc}") from exc
            time.sleep(5 * attempt)
            continue
        if resp.status_code in (200, 202):
            info(f"console sync accepted: {resp.json()}")
            return
        if resp.status_code < 500 or attempt == 3:
            raise CIError(f"console sync returned {resp.status_code}: {resp.text[:300]}")
        time.sleep(5 * attempt)
