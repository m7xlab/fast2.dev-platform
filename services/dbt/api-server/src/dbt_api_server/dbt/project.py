"""Project lifecycle: git clone/pull, dbt deps, project metadata."""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dbt_api_server.config import Settings
from dbt_api_server.errors import ProjectError
from dbt_api_server.logging import get_logger

log = get_logger(__name__)


def _run_git(*args: str, cwd: Path | None = None) -> str:
    """Run git with a hard timeout; raise ProjectError on failure."""
    git_path = shutil.which("git")
    if not git_path:
        raise ProjectError("git is not installed in the container")
    try:
        completed = subprocess.run(
            [git_path, *args],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProjectError(f"git {' '.join(args)} timed out") from exc
    if completed.returncode != 0:
        raise ProjectError(
            f"git {args[0]} failed: {completed.stderr.strip()}",
            args=" ".join(args),
            returncode=completed.returncode,
        )
    return completed.stdout.strip()


def ensure_cloned(settings: Settings) -> Path:
    """Clone the project if missing; otherwise fetch+reset to the configured branch."""
    project_path = settings.dbt_project_path
    git_url = settings.git_url.get_secret_value()

    if not git_url:
        raise ProjectError("GITLINK_SECRET is not set")

    if not project_path.exists():
        project_path.parent.mkdir(parents=True, exist_ok=True)
        log.info("cloning project", url=git_url, dest=str(project_path))
        if settings.git_branch:
            _run_git(
                "clone", "--branch", settings.git_branch, "--depth", "1", git_url, str(project_path)
            )
        else:
            _run_git("clone", "--depth", "1", git_url, str(project_path))
        return project_path

    log.info("updating existing project", path=str(project_path))
    if settings.git_branch:
        _run_git("config", "pull.rebase", "true", cwd=project_path)
        _run_git("fetch", "--depth", "1", "origin", settings.git_branch, cwd=project_path)
        _run_git("reset", "--hard", f"origin/{settings.git_branch}", cwd=project_path)
    else:
        _run_git("config", "pull.rebase", "true", cwd=project_path)
        _run_git("fetch", "--depth", "1", "origin", cwd=project_path)
        _run_git("reset", "--hard", "FETCH_HEAD", cwd=project_path)

    return project_path


def current_sha(project_path: Path) -> str:
    """HEAD commit SHA, short form."""
    if not (project_path / ".git").exists():
        return ""
    return _run_git("rev-parse", "--short", "HEAD", cwd=project_path)


def run_dbt_deps(settings: Settings) -> None:
    """Install dbt package dependencies."""
    from dbt.cli.main import dbtRunner

    project_path = settings.dbt_project_path
    if (
        not (project_path / "packages.yml").exists()
        and not (project_path / "dbt_packages").exists()
    ):
        log.info("no packages.yml; skipping dbt deps")
        return

    kwargs: dict[str, Any] = {
        "project_dir": str(project_path),
        "send_anonymous_usage_stats": False,
        "write_json": False,
    }
    if settings.profiles_dir is not None:
        kwargs["profiles_dir"] = str(settings.profiles_dir)
    if settings.dbt_profile:
        kwargs["profile"] = settings.dbt_profile
    if settings.dbt_target:
        kwargs["target"] = settings.dbt_target

    result = dbtRunner().invoke(["deps"], **kwargs)
    if not result.success:
        raise ProjectError(
            f"dbt deps failed: {result.exception or 'unknown'}",
            project_dir=str(project_path),
        )
    log.info("dbt deps completed", project_dir=str(project_path))


def refresh_project(settings: Settings) -> dict[str, Any]:
    """Pull latest code, install deps, return sha + parsed-at timestamp.

    The caller is responsible for triggering a manifest re-parse and atomic
    swap; we deliberately keep the file-system operation separate from the
    in-process manifest replacement so the API stays responsive.
    """
    started = datetime.now(UTC)
    project_path = ensure_cloned(settings)
    run_dbt_deps(settings)
    sha = current_sha(project_path)
    log.info(
        "project refreshed",
        sha=sha,
        seconds=round((datetime.now(UTC) - started).total_seconds(), 2),
    )
    return {
        "git_sha": sha,
        "refreshed_at": datetime.now(UTC).isoformat(),
        "project_dir": str(project_path),
    }


def project_exists(settings: Settings) -> bool:
    """True when a dbt_project.yml is present at the expected path."""
    return (settings.dbt_project_path / "dbt_project.yml").is_file()


def ensure_profiles_dir(settings: Settings) -> Path:
    """Resolve the directory dbt should read profiles.yml from.

    Falls back to a per-project profiles dir inside the run root if none was
    configured explicitly. Creates the directory if missing.
    """
    target = settings.profiles_dir or (settings.run_root / "profiles")
    target.mkdir(parents=True, exist_ok=True)
    return target


def dbt_binary() -> str:
    """Path to the dbt CLI, used by callers that shell out instead of dbtRunner."""
    return shutil.which("dbt") or "dbt"
