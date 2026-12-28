"""Single per-project dbt compile — see module docstring in ``__init__.py``.

API surface
-----------
The module exposes:

* :class:`CompileResult` — value object returned by :func:`compile`.
* :func:`compile`        — the canonical entry point. Runs ``dbt deps``
                            + ``dbt parse`` (one subprocess each, one
                            project), captures every artefact dbt emits
                            into ``target/``, and stamps in-process
                            counters so ``/api/dbt/engine/status`` can
                            surface per-project health.

Concurrency / threading
-----------------------
``compile`` is synchronous (it shells out to dbt). Callers wrap it in
``asyncio.to_thread`` if they need async semantics. The FastAPI
handler at ``app/routers/dbt_engine.py`` does this for the HTTP path.

Subprocess policy
-----------------
``dbt`` is invoked as a regular subprocess (NOT in-process via the
``dbt-core`` Python API) because:

* the upstream ``dbt-core`` Python API requires a fully-configured
  project on import (``RuntimeError: Could not find adapter ...``
  if the adapter plugin is missing) and pulls in
  ``google.cloud.aiplatform.models`` via ``google-cloud-storage`` 3.0
  even when only the parser is used (which is exactly the
  ``FutureWarning`` the brief warned about).
* A subprocess isolates the upstream warning path from the CP process.
* The CP image already ships ``dbt-core 1.12.1`` + ``dbt-bigquery
  1.12.1`` + ``dbdocs`` in ``/usr/local/bin`` — the subprocess can
  resolve them via the image's existing PATH.

Failure mode
------------
The compile ALWAYS returns a ``CompileResult`` (never raises). On
failure ``ok=False`` and ``error`` carries a snippet of stderr so the
caller can surface it through the API and the cache invalidation step
is skipped.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time as _time_mod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

_log = logging.getLogger("control_plane.dbt_engine.compile")

# ---------------------------------------------------------------------------
# Artefact paths — single source of truth
# ---------------------------------------------------------------------------

# dbt artefacts we cache by name. The names match the literal files
# dbt writes under ``<project>/target/`` so the cache content is
# byte-identical to what subsequent reads would serve from disk.
ARTEFACT_FILES: tuple[str, ...] = (
    "manifest.json",
    "run_results.json",
    "sources.json",
    # ``catalog.json`` is best-effort — only emitted when dbt had a
    # live warehouse connection. Listed here so downstream code that
    # walks the cache keyspace knows it MAY exist.
    "catalog.json",
)


def artefact_file(project: str, name: str) -> Path:
    """Return ``<projects_root>/<project>/target/<name>`` for an artefact.

    Helper so callers don't sprinkle Path math through routers.
    """
    if name not in ARTEFACT_FILES:
        raise ValueError(f"unknown dbt artefact: {name}")
    return Path(_projects_root()) / project / "target" / name


def _projects_root() -> str:
    """Read the projects root env var with a sensible default.

    Mirrors :data:`app.services.catalog.registry.PROJECTS_ROOT` so the
    compile and the registries stay in lock-step. We re-read every
    call so a unit-test monkeypatch of the env var is picked up
    immediately.
    """
    return (
        os.getenv("F2DC_PROJECTS_ROOT")
        or os.getenv("F2DQ_PROJECTS_ROOT")
        or os.getenv("F2QA_PROJECTS_ROOT")
        or "/data/projects"
    )


# ---------------------------------------------------------------------------
# CompileResult
# ---------------------------------------------------------------------------

@dataclass
class ArtefactSet:
    """Every dbt artefact the compile wrote + how big it is.

    Bytes counts are useful for the cache-invalidation smoke test
    (a fresh compile must increase the byte count by a non-zero
    amount unless the manifest was empty).
    """

    manifest: Optional[Path] = None
    run_results: Optional[Path] = None
    sources: Optional[Path] = None
    catalog: Optional[Path] = None
    bytes: dict[str, int] = field(default_factory=dict)

    def present(self) -> list[str]:
        """Return the names of artefacts that exist on disk."""
        out: list[str] = []
        for name in ("manifest", "run_results", "sources", "catalog"):
            p = getattr(self, name)
            if p is not None and p.is_file():
                out.append(name)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "present": self.present(),
            "bytes": dict(self.bytes),
            "files": {
                k: str(getattr(self, k)) for k in ("manifest", "run_results", "sources", "catalog")
                if getattr(self, k) is not None
            },
        }


@dataclass
class CompileResult:
    """Outcome of a single ``compile`` call.

    ``ok=False`` means the compile failed; ``error`` carries the
    human-readable reason. ``artefacts`` always reflects what is on
    disk after the call — a partial compile (deps succeeded but
    parse failed) leaves whatever was written before the failure.
    """

    project: str
    project_dir: Path
    target_dir: Path
    artefacts: ArtefactSet = field(default_factory=ArtefactSet)
    started_at: str = field(default_factory=lambda: _iso_now())
    finished_at: Optional[str] = None
    duration_seconds: Optional[float] = None
    ok: bool = False
    error: Optional[str] = None
    # Stage timing — useful when an operator wants to know whether the
    # slow phase was ``deps`` or ``parse`` (both are often slow on
    # cold starts against BigQuery).
    deps_seconds: Optional[float] = None
    parse_seconds: Optional[float] = None
    deps_returncode: Optional[int] = None
    parse_returncode: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "project": self.project,
            "project_dir": str(self.project_dir),
            "target_dir": str(self.target_dir),
            "artefacts": self.artefacts.to_dict(),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": self.duration_seconds,
            "deps_seconds": self.deps_seconds,
            "parse_seconds": self.parse_seconds,
            "deps_returncode": self.deps_returncode,
            "parse_returncode": self.parse_returncode,
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# Compile engine
# ---------------------------------------------------------------------------

# Lock per project so a second compile of the same project (manual
# + cron race) can't trample each other's target/ directory.
_project_locks: dict[str, threading.Lock] = {}
_project_locks_guard = threading.Lock()
_dbt_process_lock = threading.Lock()


def _lock_for(project: str) -> threading.Lock:
    with _project_locks_guard:
        lock = _project_locks.get(project)
        if lock is None:
            lock = threading.Lock()
            _project_locks[project] = lock
        return lock


def _iso_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(tz=timezone.utc).isoformat()


def _home_dir(project_name: str) -> Path:
    """Writable ``HOME`` for the subprocess.

    dbt reads ``~/.dbt/profiles.yml`` if DBT_PROFILES_DIR is unset, and
    the CP pod runs with ``readOnlyRootFilesystem: true`` so we can't
    use the real ``/home/cp``. Isolating per project avoids parallel
    jobs clobbering each other's state. Mirrors the convention in
    ``services/catalog/runner.py``.
    """
    home = Path("/tmp/dbt-engine-home") / project_name
    try:
        home.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return home


def _resolve_profiles_dir(project_dir: Path, home: Path) -> Path:
    """Prefer the project's ``profiles.yml`` over the empty fake ``~/.dbt``.

    Control-plane projects keep ``profiles.yml`` next to ``dbt_project.yml``
    (e.g. ``/data/projects/<name>/profiles.yml``). The CP pod uses an
    isolated writable ``HOME`` under ``/tmp/dbt-engine-home/<name>`` because
    the root FS is read-only — that home's ``.dbt/`` is intentionally empty.

    If we leave ``DBT_PROFILES_DIR`` pointing at the empty fake home (or let
    a prior ``run_dbt_steps`` call poison ``os.environ``), dbt fails with::

        Could not find profile named '<project>'

    even though the profile name in ``dbt_project.yml`` matches the key in
    the project's ``profiles.yml``. Always prefer the project dir when it
    contains ``profiles.yml``.
    """
    project_profiles = Path(project_dir) / "profiles.yml"
    if project_profiles.is_file():
        return Path(project_dir)
    return Path(home) / ".dbt"


def _ensure_profiles_dir_flag(cmd: list[str], profiles_dir: Path) -> list[str]:
    """Append ``--profiles-dir`` when the caller did not already pass one."""
    if "--profiles-dir" in cmd:
        return list(cmd)
    return [*cmd, "--profiles-dir", str(profiles_dir)]


def _wire_gcp_sa(env: dict[str, str], home: Path, project_name: str) -> None:
    """Decode ``GCP_SA_SECRET`` into ``GOOGLE_APPLICATION_CREDENTIALS`` if needed."""
    gac = env.get("GOOGLE_APPLICATION_CREDENTIALS") or os.environ.get(
        "GOOGLE_APPLICATION_CREDENTIALS"
    )
    if gac or not env.get("GCP_SA_SECRET"):
        if gac:
            env["GOOGLE_APPLICATION_CREDENTIALS"] = gac
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = gac
        return
    try:
        import base64 as _b64

        sa_json = _b64.b64decode(env["GCP_SA_SECRET"]).decode("utf-8")
        sa_path = home / "gcp_sa.json"
        sa_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(sa_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(sa_json)
        sa_path.chmod(0o600)
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(sa_path)
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(sa_path)
        _log.info("[%s] wired GCP_SA_SECRET -> %s", project_name, sa_path)
    except Exception as _sa_exc:  # noqa: BLE001
        _log.warning(
            "[%s] failed to decode GCP_SA_SECRET: %s", project_name, _sa_exc
        )


def _wire_motherduck_token(env: dict[str, str]) -> None:
    """Export the mounted ``MOTHERDUCK_TOKEN`` for dbt-duckdb if not already set."""
    if env.get("MOTHERDUCK_TOKEN"):
        return
    secrets_dir = os.getenv("MOTHERDUCK_SECRETS_DIR") or "/fast2dev/secrets/motherduck"
    token_file = Path(secrets_dir) / "MOTHERDUCK_TOKEN"
    try:
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return
    if token:
        env["MOTHERDUCK_TOKEN"] = token
        os.environ["MOTHERDUCK_TOKEN"] = token


def _run_subprocess(
    cmd: list[str],
    *,
    cwd: Path,
    project_name: str,
    stage: str,
    timeout: int = 1800,
) -> subprocess.CompletedProcess[str]:
    """Run ``cmd`` synchronously and return the ``CompletedProcess``.

    Logs stdout/stderr on failure so the operator can see *which* dbt
    model blew up (mirrors ``services/catalog/runner.py:_run_subprocess``).

    Always points dbt at the project's ``profiles.yml`` via
    ``DBT_PROFILES_DIR`` + ``--profiles-dir`` so ``dbt parse`` /
    ``dbt deps`` / ``dbt docs generate`` resolve the profile named in
    ``dbt_project.yml``.
    """
    home = _home_dir(project_name)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".dbt").mkdir(parents=True, exist_ok=True)
    profiles_dir = _resolve_profiles_dir(cwd, home)
    argv = _ensure_profiles_dir_flag(list(cmd), profiles_dir)
    env = {
        **os.environ,
        "PYTHONUNBUFFERED": "1",
        "PYTHONWARNINGS": "ignore",
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        "DBT_PROFILES_DIR": str(profiles_dir),
    }
    # Keep process-global env aligned so a later in-process dbtRunner
    # (or a subsequent compile in the same worker) does not inherit a
    # stale empty ``~/.dbt`` profiles dir from an earlier step.
    os.environ["DBT_PROFILES_DIR"] = str(profiles_dir)
    _wire_gcp_sa(env, home, project_name)
    _wire_motherduck_token(env)
    _log.info(
        "[%s] running: %s (cwd=%s, profiles_dir=%s)",
        stage,
        " ".join(argv),
        cwd,
        profiles_dir,
    )
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CompileSubprocessError(
            f"{stage} timed out after {timeout}s"
        ) from exc
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()
        snippet = "\n".join(tail[-30:]) if tail else "(no output)"
        raise CompileSubprocessError(
            f"{stage} failed (rc={completed.returncode}):\n{snippet}"
        )
    return completed


class CompileSubprocessError(RuntimeError):
    """Raised internally when a dbt subprocess exits non-zero."""


def _stamp_artefacts(target_dir: Path) -> ArtefactSet:
    """Walk ``target_dir`` and record every artefact the compile wrote."""
    arts = ArtefactSet(
        manifest=target_dir / "manifest.json",
        run_results=target_dir / "run_results.json",
        sources=target_dir / "sources.json",
        catalog=target_dir / "catalog.json",
    )
    for name in ("manifest", "run_results", "sources", "catalog"):
        p = getattr(arts, name)
        if p is not None and p.is_file():
            try:
                arts.bytes[name] = p.stat().st_size
            except OSError:
                pass
    return arts


def compile(
    name: str,
    *,
    project_root: Optional[Path] = None,
    timeout_seconds: int = 1800,
    skip_deps: bool = False,
) -> CompileResult:
    """Run ``dbt deps`` + ``dbt parse`` for a single project.

    Parameters
    ----------
    name : str
        The dbt project directory name (``<projects_root>/<name>``).
    project_root : Path | None
        Override the project root for tests. When ``None`` (the
        default), ``<projects_root>/<name>`` is used.
    timeout_seconds : int
        Per-subprocess timeout, in seconds. Defaults to 30 min — dbt
        parse against BigQuery can spike on cold starts.
    skip_deps : bool
        Skip the ``dbt deps`` stage. Useful for the ``--no-deps`` test
        harness and for the CI path that already ran ``dbt deps`` at
        materialisation time.

    Returns
    -------
    CompileResult
        ``ok=True`` iff both ``dbt deps`` and ``dbt parse`` exited 0
        AND ``target/manifest.json`` exists. Partial failures return
        ``ok=False`` with ``error`` set.
    """
    name = str(name)
    if project_root is None:
        project_root = Path(_projects_root()) / name
    else:
        project_root = Path(project_root)

    target_dir = project_root / "target"
    result = CompileResult(project=name, project_dir=project_root, target_dir=target_dir)
    started = _time_mod.monotonic()

    with _lock_for(name):
        if not (project_root / "dbt_project.yml").is_file():
            result.error = f"no dbt_project.yml at {project_root}"
            result.finished_at = _iso_now()
            result.duration_seconds = _time_mod.monotonic() - started
            result.artefacts = _stamp_artefacts(target_dir)
            _log.warning("compile skipped: %s", result.error)
            return result

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            result.error = f"cannot create {target_dir}: {exc}"
            result.finished_at = _iso_now()
            result.duration_seconds = _time_mod.monotonic() - started
            return result

        if not skip_deps:
            deps_start = _time_mod.monotonic()
            try:
                cp = _run_subprocess(
                    ["dbt", "deps", "--no-version-check"],
                    cwd=project_root,
                    project_name=name,
                    stage="dbt deps",
                    timeout=timeout_seconds,
                )
            except CompileSubprocessError as exc:
                result.deps_returncode = -1
                result.error = str(exc)
                result.finished_at = _iso_now()
                result.duration_seconds = _time_mod.monotonic() - started
                result.artefacts = _stamp_artefacts(target_dir)
                _log.warning("compile %s failed at dbt deps: %s", name, exc)
                return result
            result.deps_returncode = cp.returncode
            result.deps_seconds = _time_mod.monotonic() - deps_start
            _log.info(
                "compile %s: dbt deps ok in %.3fs",
                name, result.deps_seconds,
            )

        parse_start = _time_mod.monotonic()
        try:
            cp = _run_subprocess(
                ["dbt", "parse", "--no-version-check"],
                cwd=project_root,
                project_name=name,
                stage="dbt parse",
                timeout=timeout_seconds,
            )
        except CompileSubprocessError as exc:
            result.parse_returncode = -1
            # Don't clobber a previous deps error if both stages failed.
            if result.error is None:
                result.error = str(exc)
            else:
                result.error = f"{result.error}\n{str(exc)}"
            result.finished_at = _iso_now()
            result.duration_seconds = _time_mod.monotonic() - started
            result.artefacts = _stamp_artefacts(target_dir)
            _log.warning("compile %s failed at dbt parse: %s", name, exc)
            return result
        result.parse_returncode = cp.returncode
        result.parse_seconds = _time_mod.monotonic() - parse_start
        _log.info(
            "compile %s: dbt parse ok in %.3fs",
            name, result.parse_seconds,
        )

    result.artefacts = _stamp_artefacts(target_dir)
    result.finished_at = _iso_now()
    result.duration_seconds = _time_mod.monotonic() - started
    result.ok = result.artefacts.manifest is not None and result.artefacts.manifest.is_file()
    if not result.ok:
        result.error = (
            result.error
            or "dbt parse exited 0 but target/manifest.json is missing"
        )
    return result


# ---------------------------------------------------------------------------
# F6 — in-process dbt multi-step runner for f2dq + f2dc pipelines
# ---------------------------------------------------------------------------

@dataclass
class DbtStep:
    """A single ``dbt`` CLI invocation in a multi-step pipeline.

    Use :attr:`args` for the dbt command line after the ``dbt`` token
    (e.g. ``["run", "--select", "package:f2dq"]``). The step is run
    with the engine's project working directory + isolated ``HOME`` so
    dbt can resolve ``~/.dbt/profiles.yml`` without write access to the
    real home.
    """

    name: str
    args: list[str]
    vars: Optional[dict[str, Any]] = None
    # A non-zero rc is an expected, meaningful outcome for some steps.
    # ``dbt test`` exits 1 precisely when it CATCHES bad data, so a test
    # step must not abort the pipeline that is trying to report it.
    allow_failure: bool = False


@dataclass
class DbtStepResult:
    """Outcome of one :class:`DbtStep`."""

    name: str
    args: list[str]
    returncode: int
    duration_seconds: float
    stdout_tail: str = ""
    stderr_tail: str = ""
    ok: bool = False
    error: Optional[str] = None
    allow_failure: bool = False
    # Rows returned by a ``dbt show`` step, as JSON-ready dicts.
    rows: Optional[list[dict[str, Any]]] = None


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _rows_from_runner(resp: Any) -> Optional[list[dict[str, Any]]]:
    try:
        table = resp.result.results[0].agate_table
    except (AttributeError, IndexError, TypeError):
        return None
    if table is None:
        return None
    names = list(table.column_names)
    return [{n: _jsonable(v) for n, v in zip(names, row)} for row in table.rows]


def _rows_from_stdout(stdout: str) -> Optional[list[dict[str, Any]]]:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("show"), list):
            return payload["show"]
    return None


def run_dbt_steps(
    *,
    project_dir: Path,
    steps: list[DbtStep],
    project_name: str = "",
) -> list[DbtStepResult]:
    """Run a sequence of dbt CLI commands in a single Python process.

    This is the F6 in-process dbt path. We use :class:`dbt.cli.main.dbtRunner`
    so a single Python process executes every step in ``steps`` —
    dbt's plugin loading + project init happens once, not once per
    step. We fall back to ``subprocess.run`` if dbtRunner raises
    (older dbt-core versions pre-1.5 don't ship it).

    The function is **synchronous** and returns once every step has
    completed. Callers that need to interleave awaits (FastAPI
    request handlers, the f2dq engine) wrap this in
    ``asyncio.to_thread``.

    Telemetry off by construction — no dbt tracker, no analytics SDK,
    no outbound HTTP. The dbtRunner instance is local to the call.
    """
    project_dir = Path(project_dir).resolve()
    if not project_dir.is_dir():
        return [
            DbtStepResult(
                name="__init__",
                args=[],
                returncode=2,
                duration_seconds=0.0,
                ok=False,
                error=f"project_dir is not a directory: {project_dir}",
            )
        ]

    home = _home_dir(project_name or project_dir.name)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".dbt").mkdir(parents=True, exist_ok=True)
    # dbtRunner runs inside this process and keeps its flags, profiles dir,
    # HOME and credentials in process-wide state. Two projects regenerating
    # at once (the scheduler starts them together) would read each other's
    # profiles.yml, so in-process dbt runs one batch at a time.
    with _dbt_process_lock:
        # Prefer the project's profiles.yml — never the empty fake ~/.dbt.
        # A prior bug set DBT_PROFILES_DIR to home/.dbt (empty), which made
        # subprocess fallbacks and subsequent ``dbt parse`` calls fail with
        # ``Could not find profile named '<project>'``.
        profiles_dir = _resolve_profiles_dir(project_dir, home)
        env = os.environ.copy()
        env["HOME"] = str(home)
        env["DBT_PROFILES_DIR"] = str(profiles_dir)
        # Mirror HOME + DBT_PROFILES_DIR onto ``os.environ`` so the
        # in-process dbtRunner (which runs dbt in this Python process and
        # resolves profiles against the real ``os.environ``) honours
        # the project profiles dir — not an empty fake home.
        os.environ["HOME"] = str(home)
        os.environ["DBT_PROFILES_DIR"] = str(profiles_dir)

        # Wire GCP service-account credentials for dbt BigQuery.
        # The CP pod ships ``GCP_SA_SECRET`` in env (a base64-encoded JSON
        # SA key). Decode it into a per-project file under ``$HOME`` and
        # point ``GOOGLE_APPLICATION_CREDENTIALS`` at it so dbt-core /
        # dbt-bigquery can authenticate to BigQuery without a manual
        # setup step. We also honour ``GOOGLE_APPLICATION_CREDENTIALS``
        # if it's already set.
        #
        # The credential file is written to ``os.environ`` as well as the
        # local env dict because the in-process ``dbtRunner`` path spawns
        # BigQuery client calls on worker threads that read
        # ``os.environ`` directly (it does NOT inherit the local ``env``
        # mapping).
        _wire_gcp_sa(env, home, project_name or project_dir.name)
        _wire_motherduck_token(env)

        results: list[DbtStepResult] = []
        # Try dbtRunner first. It is the in-process path; the subprocess
        # fallback below is the legacy shim.
        use_runner = True
        try:
            from dbt.cli.main import dbtRunner  # type: ignore[import-not-found]
            runner = dbtRunner()
        except Exception:  # noqa: BLE001 — pre-1.5 dbt-core, plugin issues
            use_runner = False
            runner = None  # type: ignore[assignment]

        # dbt deps empties dbt_packages/ while it reinstalls, and a CI sync replaces
        # the whole project directory. Hold the project lock for the full batch so
        # neither can run in the middle of these steps.
        with _lock_for(project_name or project_dir.name):
            for step in steps:
                started = _time_mod.monotonic()
                argv = list(step.args)
                if step.vars:
                    argv.extend(["--vars", json.dumps(step.vars)])
                # Subprocess path needs an explicit --profiles-dir; dbtRunner
                # gets it via the profiles_dir= kwarg below.
                argv_with_profiles = _ensure_profiles_dir_flag(argv, profiles_dir)
                is_show = bool(argv) and argv[0] == "show"
                if is_show:
                    argv_with_profiles = [*argv_with_profiles, "--output", "json", "--quiet"]
                rows: Optional[list[dict[str, Any]]] = None
                if use_runner and runner is not None:
                    try:
                        # Pass project_dir via the click kwargs so dbtRunner
                        # doesn't have to rely on the Python-process CWD matching
                        # the dbt project root (the FastAPI worker is started in
                        # /app, not the project dir). Also pass profiles_dir so
                        # dbt finds profiles.yml in the project dir, not in the
                        # per-project fake $HOME.
                        resp = runner.invoke(
                            argv,
                            project_dir=str(project_dir),
                            profiles_dir=str(profiles_dir),
                        )
                        rc = 0 if resp.success else 1
                        if is_show and resp.success:
                            rows = _rows_from_runner(resp)
                        # dbtRunnerResult exposes only ``success``/``exception``/
                        # ``result``; capture the underlying dbt logger output via
                        # the RunExecutionResult when present so failures are
                        # debuggable. Otherwise fall back to the exception text.
                        _runner_stdout = ""
                        _runner_stderr = ""
                        if not resp.success and resp.exception is not None:
                            _runner_stderr = (
                                f"{type(resp.exception).__name__}: {resp.exception}"
                            )[-2000:]
                        elif not resp.success:
                            try:
                                _msgs = [
                                    str(getattr(r, "message", "") or "")
                                    for r in (getattr(resp.result, "results", None) or [])
                                ]
                                _runner_stderr = "\n".join(m for m in _msgs if m)[-2000:]
                            except Exception:  # noqa: BLE001
                                _runner_stderr = ""
                        stdout_tail = _runner_stdout[-2000:]
                        stderr_tail = _runner_stderr[-2000:]
                    except SystemExit as e:  # dbtRunner calls sys.exit on parse errors
                        rc = int(e.code) if e.code is not None else 1
                        stdout_tail = ""
                        stderr_tail = f"dbtRunner SystemExit: rc={rc}"
                    except Exception as exc:  # noqa: BLE001
                        # Plugin or runtime error inside dbtRunner — fall back
                        # to subprocess for this step and the rest of the batch.
                        use_runner = False
                        _log.warning("dbtRunner failed for step %s (%s); falling back to subprocess", step.name, exc)
                        proc = subprocess.run(
                            ["dbt", *argv_with_profiles],
                            cwd=str(project_dir),
                            env=env,
                            capture_output=True,
                            text=True,
                            check=False,
                        )
                        rc = proc.returncode
                        if is_show and rc == 0:
                            rows = _rows_from_stdout(proc.stdout)
                        stdout_tail = proc.stdout[-2000:]
                        stderr_tail = proc.stderr[-2000:]
                else:
                    proc = subprocess.run(
                        ["dbt", *argv_with_profiles],
                        cwd=str(project_dir),
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    rc = proc.returncode
                    if is_show and rc == 0:
                        rows = _rows_from_stdout(proc.stdout)
                    stdout_tail = proc.stdout[-2000:]
                    stderr_tail = proc.stderr[-2000:]

                duration = _time_mod.monotonic() - started
                result = DbtStepResult(
                    name=step.name,
                    args=argv,
                    returncode=rc,
                    duration_seconds=duration,
                    stdout_tail=stdout_tail,
                    stderr_tail=stderr_tail,
                    ok=(rc == 0),
                    error=None if rc == 0 else f"dbt {step.args[0] if step.args else '?'} failed (rc={rc})",
                    allow_failure=step.allow_failure,
                    rows=rows,
                )
                results.append(result)
                if rc != 0:
                    _log.warning(
                        "dbt step %s failed (rc=%d, %.2fs): %s",
                        step.name, rc, duration, result.error,
                    )
                    # Stop the pipeline on the first failure so we don't pile on
                    # broken intermediate state. Steps marked ``allow_failure``
                    # let the batch continue, so a ``dbt test`` that finds bad
                    # data doesn't block the export steps reporting it.
                    if not step.allow_failure:
                        break

        return results


def run_operation(
    *,
    project_dir: Path,
    macro_name: str,
    args: Optional[dict[str, Any]] = None,
    project_name: str = "",
) -> DbtStepResult:
    """F6 — invoke a single dbt macro via ``dbt run-operation`` in-process.

    This is the helper F6 added so the f2dq engine can call macros
    like ``f2dq.generate_overview`` and ``f2dq.export_alerts``
    without shelling out. Returns a :class:`DbtStepResult` so callers
    can inspect ``stdout_tail`` / ``stderr_tail`` for diagnostics.

    Parameters
    ----------
    project_dir : Path
        The dbt project root (contains ``dbt_project.yml``).
    macro_name : str
        The macro to invoke, namespaced by package
        (``f2dq.generate_overview``).
    args : dict | None
        Macro arguments. Serialised to YAML on the dbt CLI side via
        ``--args``.
    project_name : str
        Optional override for the per-project HOME dir (``~/.dbt``
        lives under here). Defaults to ``project_dir.name``.
    """
    import yaml  # local import — only required when this helper runs

    argv = ["run-operation", macro_name]
    if args:
        argv.extend(["--args", yaml.safe_dump(args, default_flow_style=False)])
    step = DbtStep(name=f"run_op_{macro_name}", args=argv)
    results = run_dbt_steps(
        project_dir=project_dir,
        steps=[step],
        project_name=project_name or project_dir.name,
    )
    return results[0]
