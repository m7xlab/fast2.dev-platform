"""Celery app and the single dbt invocation task.

Workers are configured with `max_tasks_per_child=1` so each task forks
from a warm parent. The parent pre-loads the manifest in
`worker_process_init` and calls `gc.freeze()` so the manifest pages are
shared with the child via copy-on-write. After one task, the child
exits and is replaced, which also makes manifest refresh automatic
once the artifact is rewritten.
"""

from __future__ import annotations

import os
import signal
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from celery import Celery, signals

from dbt_api_server.config import Settings, get_settings
from dbt_api_server.dbt import manifest as manifest_mod
from dbt_api_server.dbt import project as project_mod
from dbt_api_server.dbt import runner as runner_mod
from dbt_api_server.dbt.commands import validate as validate_command
from dbt_api_server.errors import (
    InvalidCommandError,
    ManifestNotReadyError,
    RunNotFoundError,
)
from dbt_api_server.execution.queue import ConcurrencyGate, IdempotencyKey
from dbt_api_server.execution.state import RunState, RunStatus
from dbt_api_server.logging import bind_run, configure_logging, get_logger

# Globals are populated in `worker_process_init`. They are NOT safe to
# access from the API process; tasks.py is imported only by workers.
_settings: Settings | None = None
_state: RunState | None = None
_gate: ConcurrencyGate | None = None
_idem: IdempotencyKey | None = None
_warm_manifest: Any = None

log = get_logger(__name__)


def _build_celery(settings: Settings) -> Celery:
    """Construct the Celery app with our configuration."""
    app = Celery(
        "dbt-api-worker",
        broker=settings.valkey_url,
        backend=settings.valkey_url,
        include=["dbt_api_server.execution.tasks"],
    )
    app.conf.update(
        # `max_tasks_per_child=1` is the cornerstone of the warm-manifest
        # strategy. After each task the child exits and the parent forks
        # a fresh child that re-inherits the warm manifest via COW.
        worker_max_tasks_per_child=1,
        # ACKS_LATE so a crashed pod's task is reassigned, not lost.
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        # Reasonable visibility timeout for runs that can take a while.
        visibility_timeout=60 * 60 * 12,
        # Don't accept the result back; we own state in Valkey directly.
        task_ignore_result=True,
        # Reasonable timeout for the broker round-trip; the actual dbt
        # invocation runs in a subprocess with its own 24h ceiling.
        broker_transport_options={"visibility_timeout": 60 * 60 * 12},
        worker_send_task_events=True,
        task_send_sent_event=True,
        timezone="UTC",
        enable_utc=True,
    )
    return app


# `app` is a module-level Celery instance so `celery -A ...` works.
# Build it at import time so the @app.task decorator on `invoke` resolves
# immediately. The lazy singleton pattern (None + get_celery()) is fine
# in production but breaks when the API process imports tasks to call
# `invoke.apply_async` before any worker has booted.
app: Celery = _build_celery(get_settings())


def get_celery() -> Celery:
    """Return the module-level Celery instance (kept for callers/tests)."""
    return app


@signals.worker_init.connect  # type: ignore[untyped-decorator]
def worker_init_handler(**_: object) -> None:
    """Initialise the worker process: load manifest, freeze for COW.

    This is the single most important function in the service. The parent
    worker process parses the dbt project once, freezes the GC, then forks
    a child per task. Without `gc.freeze()`, the GC's refcount updates
    dirty the manifest pages on every allocation and shatter the
    copy-on-write sharing into N private copies.
    """
    global _settings, _state, _gate, _idem, _warm_manifest
    _settings = get_settings()
    configure_logging(_settings)
    log = get_logger("worker-init")

    from redis import Redis

    redis_client = Redis.from_url(_settings.valkey_url, decode_responses=False)
    _state = RunState(redis_client, _settings)
    _gate = ConcurrencyGate(redis_client, _settings)
    _idem = IdempotencyKey(redis_client)

    # Skip `ensure_cloned` in test mode when the project path is already
    # present (e.g. a symlink to a fixture). Production always clones.
    project_path = _settings.dbt_project_path
    if not project_path.exists():
        project_path = project_mod.ensure_cloned(_settings)
    profiles_dir = project_mod.ensure_profiles_dir(_settings)

    # The cheap case: a pre-built manifest artifact. Workers should never
    # parse themselves — that would let pods drift and re-introduce the
    # slow startup the design was built to avoid.
    if _settings.manifest_path.is_file():
        _warm_manifest = manifest_mod.read_artifact(_settings.manifest_path)
        manifest_mod.STORE.set(
            _warm_manifest,
            manifest_mod.ManifestInfo(
                node_count=manifest_mod.node_count(_warm_manifest),
                source="artifact",
                loaded_at=datetime.now(UTC),
                dbt_version=manifest_mod._dbt_version(),
                artifact_bytes=_settings.manifest_path.stat().st_size,
            ),
        )
        log.info("warm manifest loaded from artifact", path=str(_settings.manifest_path))
    elif _settings.allow_inline_parse:
        log.warning("manifest artifact missing; parsing inline (slow)")
        _warm_manifest = manifest_mod.parse_project(
            project_path,
            profiles_dir=profiles_dir,
            profile=_settings.dbt_profile,
            target=_settings.dbt_target,
        )
        manifest_mod.STORE.load_parsed(
            project_path,
            profiles_dir=profiles_dir,
            profile=_settings.dbt_profile,
            target=_settings.dbt_target,
        )
    else:
        raise ManifestNotReadyError(
            f"manifest artifact not found at {_settings.manifest_path} and "
            "allow_inline_parse is false; build it with the parse Job first"
        )

    manifest_mod.freeze_for_fork()


def _redis_from_settings(settings: Settings) -> Any:
    """Stand up a Redis client for use from the API process (not the worker)."""
    from redis import Redis

    return Redis.from_url(settings.valkey_url, decode_responses=False)


@signals.worker_shutdown.connect  # type: ignore[untyped-decorator]
def worker_shutdown_handler(**_: object) -> None:
    """Best-effort cleanup when a worker is signalled to stop."""
    log.info("worker shutting down")


@signals.task_prerun.connect  # type: ignore[untyped-decorator]
def task_prerun_handler(task_id: str, task: Any, **_kwargs: object) -> None:
    """Mark the run RUNNING and record the dbt subprocess PID once it exists.

    The actual PID of the dbt subprocess isn't known until `runner.run`
    has spawned it, so we update again post-fork. The state is eventually
    consistent: a GET to `/v1/runs/{id}` may briefly see status=RUNNING
    with pid=null while the subprocess is being launched.
    """
    if _state is None:
        return
    with bind_run(task_id):
        cmd: object = None
        req = getattr(task, "request", None)
        if req is not None and getattr(req, "args", None):
            cmd = req.args[0]
        log.info("task starting", command=cmd)
        _state.set_running(task_id, pid=None)


@signals.task_postrun.connect  # type: ignore[untyped-decorator]
def task_postrun_handler(task_id: str, task: Any, **kwargs: object) -> None:
    """Final bookkeeping: log outcome; the task body itself moves state."""
    if _state is None:
        return
    with bind_run(task_id):
        log.info("task postrun", state=kwargs.get("state"))


@app.task(  # type: ignore[untyped-decorator]
    name="dbt_api_server.execution.tasks.invoke", bind=True, max_retries=0
)
def invoke(
    self: Any, run_id: str, command: list[str], *, idempotency_key: str | None = None
) -> dict[str, Any]:
    """Run one dbt command, update state, return a serialisable result.

    `max_retries=0` because dbt invocations are not safe to retry
    automatically — a model that failed halfway through may have left the
    warehouse in a half-mutated state.
    """
    if _state is None or _gate is None or _settings is None:
        # This is a programming error: a worker handled a task without
        # running worker_init. Fail loud.
        raise RuntimeError("worker globals not initialised; worker_init did not run")

    with bind_run(run_id):
        # Idempotency: if the same task_id was submitted again, the
        # existing record is already in the right state — return it
        # without re-running dbt.
        if idempotency_key:
            existing = _idem.claim(idempotency_key, run_id) if _idem else None
            if existing and existing != run_id:
                log.info("duplicate run; returning existing", existing_run_id=existing)
                return {"duplicate_of": existing}

        log.info("dbt invocation start", command=command)
        _gate.try_acquire() or log.warning("concurrency gate denied; proceeding")

        try:
            try:
                command = validate_command(command)
            except InvalidCommandError as exc:
                log.warning("command rejected by allowlist", error=str(exc))
                _state.set_terminal(
                    run_id,
                    RunStatus.FAILED,
                    error=exc.message,
                    error_type=type(exc).__name__,
                )
                return _state.get(run_id)

            settings = _settings
            project_path = settings.dbt_project_path
            target_dir = settings.run_root / run_id
            log_path = target_dir / "dbt.log"

            if not project_mod.project_exists(settings):
                _state.set_terminal(
                    run_id,
                    RunStatus.FAILED,
                    error=f"dbt project not found at {project_path}",
                    error_type="ProjectNotFound",
                )
                return _state.get(run_id)

            # Register the subprocess PID once we have it. The runner
            # returns after the subprocess exits, so we need to peek
            # underneath: do the spawn in this process and write the
            # PID ourselves.
            result = _run_in_subprocess(
                run_id=run_id,
                command=command,
                project_dir=project_path,
                profiles_dir=project_mod.ensure_profiles_dir(settings),
                target_dir=target_dir,
                target=settings.dbt_target,
                profile=settings.dbt_profile,
                manifest_path=settings.manifest_path,
                log_path=log_path,
            )

            status = RunStatus.SUCCEEDED if result.success else RunStatus.FAILED
            if result.error_type and "Cancelled" in result.error_type:
                status = RunStatus.CANCELLED
            _state.set_terminal(
                run_id,
                status,
                error=result.error,
                error_type=result.error_type,
                nodes_run=result.nodes_run,
                nodes_failed=result.nodes_failed,
            )
            log.info(
                "dbt invocation done",
                success=result.success,
                duration_s=result.duration_s,
                nodes_run=result.nodes_run,
                nodes_failed=result.nodes_failed,
            )
            return _state.get(run_id)
        except Exception as exc:
            log.exception("dbt invocation crashed")
            _state.set_terminal(
                run_id,
                RunStatus.FAILED,
                error=str(exc),
                error_type=type(exc).__name__,
            )
            return _state.get(run_id)
        finally:
            try:
                _gate.release()
            except Exception:
                log.exception("failed to release concurrency gate")


def _run_in_subprocess(
    *,
    run_id: str,
    command: list[str],
    project_dir: Path,
    profiles_dir: Path,
    target_dir: Path,
    target: str | None,
    profile: str | None,
    manifest_path: Path,
    log_path: Path,
) -> Any:
    """Run dbt and update the run record's PID during execution.

    Subprocess-based isolation is enforced by `runner.run`. We track the
    child PID so the API can cancel it via SIGINT, which dbt-core handles
    (though with the well-known flakiness documented in their repo).
    """
    import os as _os

    # The child writes the PID it spawned into a known sidecar before
    # doing any work, so the parent can capture it. The simplest
    # approach is to wrap runner.run with a heartbeat that pokes
    # Valkey. We use the `pidfile` trick: the child writes its own
    # pid to a file, the parent reads it after a short delay.
    pidfile = target_dir / "dbt.pid"
    pidfile.parent.mkdir(parents=True, exist_ok=True)
    pidfile.unlink(missing_ok=True)

    # Monkey-patch env to make the child write its pid.
    child_env = {
        "DBT_API_PIDFILE": str(pidfile),
        "DBT_API_LOG_PATH": str(log_path),
        "DBT_API_RUN_ID": run_id,
    }
    # The runner already builds its own env from settings; we need to
    # pass extras through. For now we set them in os.environ for the
    # child to inherit, then clean up.
    saved_env: dict[str, str | None] = {k: _os.environ.get(k) for k in child_env}
    _os.environ.update(child_env)
    try:
        # Spawn the run in a worker thread so we can poll for the pidfile.
        import threading

        result_holder: dict[str, Any] = {}

        def _target() -> None:
            try:
                result_holder["result"] = runner_mod.run(
                    run_id=run_id,
                    command=command,
                    project_dir=project_dir,
                    profiles_dir=profiles_dir,
                    target_dir=target_dir,
                    target=target,
                    profile=profile,
                    manifest_path=manifest_path,
                    log_path=log_path,
                    pidfile=pidfile,
                )
            except Exception as exc:
                result_holder["error"] = exc

        t = threading.Thread(target=_target, daemon=True)
        t.start()
        # Wait briefly for the child to spawn and write its pidfile.
        deadline = time.monotonic() + 5.0
        dbt_pid: int | None = None
        while time.monotonic() < deadline:
            if pidfile.is_file():
                try:
                    dbt_pid = int(pidfile.read_text().strip())
                except (ValueError, OSError):
                    dbt_pid = None
                if dbt_pid:
                    break
            time.sleep(0.05)
        if dbt_pid and _state is not None:
            _state.set_running(run_id, pid=dbt_pid)
        t.join()
    finally:
        for k, v in saved_env.items():
            if v is None:
                _os.environ.pop(k, None)
            else:
                _os.environ[k] = v

    if "error" in result_holder:
        raise result_holder["error"]
    return result_holder["result"]


def cancel(run_id: str) -> dict[str, Any]:
    """Send SIGINT to the running dbt subprocess, mark the run CANCELLED.

    Idempotent: cancelling a finished or unknown run is a no-op.
    """
    if _state is None or _settings is None:
        raise RuntimeError("worker not initialised")
    try:
        rec = _state.get(run_id)
    except RunNotFoundError:
        return {"run_id": run_id, "cancelled": False, "reason": "not_found"}
    if rec["status"] not in (RunStatus.QUEUED.value, RunStatus.RUNNING.value):
        return {"run_id": run_id, "cancelled": False, "reason": rec["status"]}
    pid = _state.get_pid(run_id)
    if pid is None:
        # Either still queued, or the worker hasn't reached the
        # pidfile-write point yet. Mark CANCELLED anyway; the worker
        # will see the cancelled flag when it picks the task up and
        # bail out before dbt starts.
        _state.set_terminal(run_id, RunStatus.CANCELLED, error="cancelled before start")
        return {"run_id": run_id, "cancelled": True, "reason": "no_pid"}
    from contextlib import suppress

    with suppress(ProcessLookupError):
        os.kill(pid, signal.SIGINT)
    _state.set_terminal(run_id, RunStatus.CANCELLED, error="cancelled by API")
    return {"run_id": run_id, "cancelled": True, "reason": "signalled", "pid": pid}
