"""Per-run subprocess entry point.

Invoked by `dbt_api_server.dbt.runner.run` via subprocess so each dbt
invocation runs in a fresh interpreter. dbt-core's global state (adapter
registry, partial-parse cache, plugin registry) mutates during a run and
is not safe to share across invocations.

Configuration arrives via environment variables set by the parent.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from dbt_api_server.logging import bind_run, get_logger

# These keys mirror the FastAPI request fields. Keep in sync with the
# schema in `dbt_api_server.api.schemas`.
_ENV = (
    "DBT_API_RUN_ID",
    "DBT_API_COMMAND",
    "DBT_API_PROJECT_DIR",
    "DBT_API_PROFILES_DIR",
    "DBT_API_TARGET_DIR",
    "DBT_API_TARGET",
    "DBT_API_PROFILE",
    "DBT_API_MANIFEST_PATH",
    "DBT_API_LOG_PATH",
    "DBT_API_LOG_LEVEL",
)


def main() -> int:
    """Execute a single dbt command, write a result sidecar, return 0/1."""
    missing = [k for k in _ENV if k not in os.environ]
    if missing:
        sys.stderr.write(f"missing env vars in child: {missing}\n")
        return 2

    run_id = os.environ["DBT_API_RUN_ID"]
    command = json.loads(os.environ["DBT_API_COMMAND"])
    project_dir = Path(os.environ["DBT_API_PROJECT_DIR"])
    profiles_dir = os.environ.get("DBT_API_PROFILES_DIR") or None
    target_dir = Path(os.environ["DBT_API_TARGET_DIR"])
    target = os.environ.get("DBT_API_TARGET") or None
    profile = os.environ.get("DBT_API_PROFILE") or None
    manifest_path = Path(os.environ["DBT_API_MANIFEST_PATH"])
    log_path = Path(os.environ["DBT_API_LOG_PATH"])

    # The parent tracks our PID for cancellation. Write it before doing
    # anything else so a SIGINT arrives while we're still bootstrapping.
    pidfile = os.environ.get("DBT_API_PIDFILE")
    if pidfile:
        Path(pidfile).write_text(str(os.getpid()))

    # Child runs in its own process so we bypass the parent's structlog
    # setup. Use console output for the few lines the child will log.
    configure_logging_for_child()
    log = get_logger("dbt-child")
    with bind_run(run_id):
        log.info("dbt child starting", command=command, project_dir=str(project_dir))
        started = datetime.now(UTC)
        try:
            from dbt.cli.main import dbtRunner

            kwargs: dict[str, object] = {
                "project_dir": str(project_dir),
                "target_dir": str(target_dir),
                "send_anonymous_usage_stats": False,
                "write_json": True,
            }
            if profiles_dir:
                kwargs["profiles_dir"] = profiles_dir
            if target:
                kwargs["target"] = target
            if profile:
                kwargs["profile"] = profile

            # Load the warm manifest from disk. This is the per-run cost
            # (msgpack round-trip, ~1s for a 1000-node project) and the
            # reason parsing is decoupled from serving.
            from dbt_api_server.dbt.manifest import read_artifact

            manifest = read_artifact(manifest_path)
            kwargs["manifest"] = manifest

            result = dbtRunner().invoke(command, **kwargs)
            finished = datetime.now(UTC)
            success = bool(result.success)

            payload: dict[str, object] = {
                # Datetime objects, not strings, so the parent's
                # RunResult.from_dict -> datetime.fromisoformat path is
                # exercised cleanly and not the two-string round-trip dance.
                "started_at": started,
                "finished_at": finished,
                "duration_s": (finished - started).total_seconds(),
                "success": success,
            }
            if not success and result.exception is not None:
                payload["error"] = str(result.exception)
                payload["error_type"] = type(result.exception).__name__
            elif result.result is not None and hasattr(result.result, "results"):
                try:
                    payload["nodes_run"] = sum(
                        1
                        for r in result.result.results
                        if getattr(r, "status", None) and "success" in str(r.status).lower()
                    )
                    payload["nodes_failed"] = sum(
                        1
                        for r in result.result.results
                        if getattr(r, "status", None) and "fail" in str(r.status).lower()
                    )
                except (AttributeError, TypeError):
                    pass
        except Exception as exc:
            finished = datetime.now(UTC)
            payload = {
                "started_at": started,
                "finished_at": finished,
                "duration_s": (finished - started).total_seconds(),
                "success": False,
                "error": str(exc),
                "error_type": type(exc).__name__,
            }
            log.exception("dbt child failed")
            code = 1
        else:
            code = 0 if success else 1
            log.info("dbt child finished", success=success, duration_s=payload["duration_s"])

    sidecar = log_path.with_suffix(".result.json")
    # Serialise datetime objects to ISO strings so the sidecar is plain
    # JSON; the parent rebuilds datetime instances via RunResult.from_dict.
    serializable = {
        k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in payload.items()
    }
    sidecar.write_text(json.dumps(serializable, default=str))
    return code


def configure_logging_for_child() -> None:
    """Minimal console logger for the per-run child."""
    try:
        from dbt_api_server.config import LogFormat, Settings
        from dbt_api_server.logging import configure_logging

        configure_logging(
            Settings(
                log_level=os.environ.get("DBT_API_LOG_LEVEL", "INFO"),
                log_format=LogFormat.CONSOLE,
            )
        )
    except Exception:
        import logging as _logging

        _logging.basicConfig(level=_logging.INFO)


if __name__ == "__main__":
    sys.exit(main())
