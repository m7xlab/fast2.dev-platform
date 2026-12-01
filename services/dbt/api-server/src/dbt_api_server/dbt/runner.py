"""Run a validated dbt command in a per-run subprocess.

The actual dbt execution lives in `dbt_api_server.dbt._child_entry` so each
invocation runs in a fresh interpreter — dbt-core mutates globals (adapter
registry, partial-parse cache, plugin registry) and is not safe to share
across runs.

This module is the thin shell: build env vars, redirect stdout to the
per-run log file, read the JSON sidecar the child writes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dbt_api_server.dbt.runner_types import RunResult
from dbt_api_server.errors import ProjectError
from dbt_api_server.logging import bind_run, get_logger

log = get_logger(__name__)

# Hard upper bound on a single dbt invocation. Matches the API request
# timeout slack; raise by extending dbt-core's own timeout config, not here.
_DEFAULT_TIMEOUT_S = 24 * 60 * 60


def _now_iso() -> str:
    """UTC ISO-8601 with seconds precision."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _env_for_child(
    *,
    run_id: str,
    command: list[str],
    project_dir: Path,
    profiles_dir: Path | None,
    target_dir: Path,
    target: str | None,
    profile: str | None,
    manifest_path: Path,
    log_path: Path,
    log_level: str,
    pidfile: Path | None = None,
) -> dict[str, str]:
    """Build the env passed to the per-run subprocess."""
    env = dict(os.environ)
    env.update(
        {
            "DBT_API_RUN_ID": run_id,
            "DBT_API_COMMAND": json.dumps(command),
            "DBT_API_PROJECT_DIR": str(project_dir),
            "DBT_API_PROFILES_DIR": str(profiles_dir) if profiles_dir else "",
            "DBT_API_TARGET_DIR": str(target_dir),
            "DBT_API_TARGET": target or "",
            "DBT_API_PROFILE": profile or "",
            "DBT_API_MANIFEST_PATH": str(manifest_path),
            "DBT_API_LOG_PATH": str(log_path),
            "DBT_API_LOG_LEVEL": log_level,
            "DBT_API_PIDFILE": str(pidfile) if pidfile else "",
            # Make sure dbt cannot accidentally reach a different project.
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def _read_sidecar(sidecar: Path) -> dict[str, Any]:
    """Read the JSON result the child wrote alongside the log file."""
    if not sidecar.is_file():
        raise ProjectError("dbt child finished without a result sidecar", sidecar=str(sidecar))
    try:
        parsed: object = json.loads(sidecar.read_text())
    except json.JSONDecodeError as exc:
        raise ProjectError(
            "dbt child wrote an invalid result sidecar",
            sidecar=str(sidecar),
            detail=str(exc),
        ) from exc
    if not isinstance(parsed, dict):
        raise ProjectError(
            "dbt child sidecar was not a JSON object",
            sidecar=str(sidecar),
            actual_type=type(parsed).__name__,
        )
    return parsed


def run(
    *,
    run_id: str,
    command: list[str],
    project_dir: Path,
    profiles_dir: Path | None,
    target_dir: Path,
    target: str | None,
    profile: str | None,
    manifest_path: Path,
    log_path: Path,
    log_level: str = "INFO",
    pidfile: Path | None = None,
    timeout_s: int = _DEFAULT_TIMEOUT_S,
) -> RunResult:
    """Run a single dbt command in a per-run subprocess, return the outcome."""
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    child_entry = Path(__file__).parent / "_child_entry.py"
    child_cmd = [sys.executable, str(child_entry)]
    child_env = _env_for_child(
        run_id=run_id,
        command=command,
        project_dir=project_dir,
        profiles_dir=profiles_dir,
        target_dir=target_dir,
        target=target,
        profile=profile,
        manifest_path=manifest_path,
        log_path=log_path,
        log_level=log_level,
        pidfile=pidfile,
    )

    with bind_run(run_id):
        log.info(
            "dbt subprocess start",
            command=command,
            project_dir=str(project_dir),
            target_dir=str(target_dir),
        )
        started = datetime.now(UTC)
        try:
            with log_path.open("ab", buffering=0) as logf:
                completed = subprocess.run(
                    child_cmd,
                    env=child_env,
                    cwd=project_dir,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    check=False,
                    timeout=timeout_s,
                )
        except subprocess.TimeoutExpired:
            finished = datetime.now(UTC)
            log.error("dbt subprocess timed out", timeout_s=timeout_s)
            return RunResult(
                run_id=run_id,
                success=False,
                started_at=started,
                finished_at=finished,
                duration_s=(finished - started).total_seconds(),
                error=f"dbt invocation exceeded {timeout_s}s timeout",
                error_type="TimeoutExpired",
            )
        except OSError as exc:
            finished = datetime.now(UTC)
            log.error("dbt subprocess could not be launched", error=str(exc))
            return RunResult(
                run_id=run_id,
                success=False,
                started_at=started,
                finished_at=finished,
                duration_s=(finished - started).total_seconds(),
                error=f"could not launch dbt subprocess: {exc}",
                error_type="OSError",
            )

    sidecar = log_path.with_suffix(".result.json")
    payload: dict[str, Any] = _read_sidecar(sidecar)
    if completed.returncode not in (0, 1) and payload.get("success"):
        # The child thought it succeeded but the process exited with an
        # error code. Trust the exit code over the child's report.
        payload["success"] = False
        payload["error"] = payload.get("error") or f"dbt exited with code {completed.returncode}"
        payload["error_type"] = payload.get("error_type") or "NonZeroExit"
    payload["run_id"] = run_id
    log.info(
        "dbt subprocess done",
        success=payload.get("success"),
        duration_s=payload.get("duration_s"),
        returncode=completed.returncode,
    )
    return RunResult.from_dict(payload)
