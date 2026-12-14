"""F2DC (fast2.dev Data Catalog) regeneration runner.

Owns a small thread pool that runs the per-project dbt compile and then the
in-process f2dc site generator for a single dbt project at a time (max 2 in
parallel). It reads the dbt artifacts the compile emits under the project's
``target/`` directory:

  ``<projects_root>/<name>/target/manifest.json``      (from dbt)
  ``<projects_root>/<name>/target/catalog.json``       (from dbt, optional)

and writes the built catalog site + JSON artefacts to the shared reports PVC
(same volume f2dq uses — no new volumes):

  ``<reports_root>/<name>/f2dc/index.html``             (themed overview)
  ``<reports_root>/<name>/f2dc/model/<name>.html``      (per-model pages)
  ``<reports_root>/<name>/f2dc/{lineage,erd,columns}.html``
  ``<reports_root>/<name>/f2dc/{data,overview,lineage,column_lineage,erd}.json``

The site is served by the ``/api/f2dc/projects/<n>/files/...`` endpoint —
the iframe on the ``/f2dc/<n>/view`` SPA route loads it from
``/api/f2dc/projects/<n>/files/index.html``.

Status is tracked in an in-memory dict keyed by project name. The DB
columns ``CatalogProject.last_status`` / ``last_build_at`` / ``last_error``
mirror the same state for ops who hit Postgres directly; the in-memory
copy is the authoritative source of truth for the SPA's poll loop.

``regenerate()`` is intentionally synchronous; it returns once the
subprocess finishes so the API caller can render "OK" / "ERROR" without
a second round-trip. The scheduler calls it from a worker thread and the
HTTP handler calls it from a worker thread (``asyncio.to_thread``).

DB writes happen on the **sync** SQLAlchemy engine (psycopg2) because the
runner thread is *outside* the FastAPI event loop — calling
``asyncio.run`` on a new loop raises ``RuntimeError: got Future attached
to a different loop`` when the existing ``asyncpg`` engine is shared
across loops. Mirrors the f2dq runner pattern exactly.
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models.catalog import CatalogBuild, CatalogProject
from app.services.catalog.registry import (
    PROJECTS_ROOT,
    _count_columns,
    _count_models,
    _dir_size_bytes,
    _safe_read_json,
    manifest_path,
    report_site_dir,
)

logger = logging.getLogger("control_plane.f2dc.runner")


# ---------------------------------------------------------------------------
# Sync DB engine for runner writes (separate from the async FastAPI engine)
# ---------------------------------------------------------------------------
# The FastAPI app uses an asyncpg engine bound to the uvicorn event loop.
# The runner executes on a thread pool executor with no event loop, so
# sharing that engine raises ``RuntimeError: got Future attached to a
# different loop``. We spin up a dedicated psycopg2 engine + sessionmaker
# on first use and reuse it for every DB write the runner performs.
# ---------------------------------------------------------------------------

_sync_engine = None
_sync_session: Optional[sessionmaker[Session]] = None
_sync_engine_lock = threading.Lock()


def _get_sync_session_factory() -> sessionmaker[Session]:
    """Lazily build a psycopg2 sessionmaker for the runner thread.

    The DSN comes from ``settings.db_dsn_sync`` (psycopg2 flavour) so we
    don't need to re-parse the async DSN. ``pool_pre_ping=True`` survives
    the long sleep between regens on a quiet cluster.
    """
    global _sync_engine, _sync_session
    with _sync_engine_lock:
        if _sync_session is None:
            _sync_engine = create_engine(
                settings.db_dsn_sync,
                pool_pre_ping=True,
                pool_size=2,
                max_overflow=2,
                future=True,
            )
            _sync_session = sessionmaker(
                bind=_sync_engine,
                expire_on_commit=False,
                autoflush=False,
                class_=Session,
            )
    return _sync_session


# ---------------------------------------------------------------------------
# Status (in-memory mirror of the DB row, with extra fields the SPA needs)
# ---------------------------------------------------------------------------

@dataclass
class BuildStatus:
    name: str
    state: str  # idle|running|success|error
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error: Optional[str] = None
    build_id: Optional[int] = None
    trigger: str = "manual"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "error": self.error,
            "build_id": self.build_id,
            "trigger": self.trigger,
        }


# ---------------------------------------------------------------------------
# Runner singleton
# ---------------------------------------------------------------------------

class CatalogRegenerationRunner:
    """Run dbdocs regenerations on a small thread pool (F2DC engine).

    A single instance owns the pool so multiple API calls don't accidentally
    spin up ten dbt subprocesses. ``max_workers=2`` is a deliberately small
    number: dbt + dbdocs is IO-light (mostly warehouse RPCs) but it can
    spike a single connection pool, so two concurrent projects is plenty
    for a one-replica deployment. Mirrors the f2dq runner.
    """

    def __init__(self, max_workers: int = 2) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="f2dc-runner",
        )
        self._statuses: dict[str, BuildStatus] = {}
        self._lock = threading.Lock()
        # project_name -> Future for the currently-running build.
        # Populated by ``regenerate()`` and cleared by an
        # ``add_done_callback`` once the future completes so the next
        # click / cron tick / CI sync after completion starts a fresh
        # run cleanly. Mirrors the f2dq runner's coalesce.
        self._inflight: dict[str, "Future[BuildStatus]"] = {}

    # ----- Status helpers ----------------------------------------------------

    def get_status(self, name: str) -> BuildStatus:
        with self._lock:
            return self._statuses.setdefault(name, BuildStatus(name=name, state="idle"))

    def list_statuses(self) -> list[BuildStatus]:
        with self._lock:
            return list(self._statuses.values())

    def _set_status(self, status: BuildStatus) -> None:
        with self._lock:
            self._statuses[status.name] = status

    # ----- Public entry point -----------------------------------------------

    def regenerate(self, name: str, *, trigger: str = "manual") -> "Future[BuildStatus]":
        """Submit a regeneration; return a Future that resolves to the final status.

        Synchronous callers can ``future.result()`` (block). Async callers
        can ``await asyncio.wrap_future(future)``. The DB / in-memory state
        is updated as the build progresses.

        Coalescing: if a build for ``name`` is already in flight (any
        trigger source: manual, cron, ci), the caller gets back the
        **same** Future instead of a parallel pipeline — a fast CI push
        burst must not stack two dbt compiles that overwrite the site
        artefacts mid-flight. Mirrors the f2dq runner's contract.
        The ``_inflight`` slot is registered *before* the done-callback
        is attached and the callback is attached *outside* the lock
        (``add_done_callback`` fires synchronously on an already-finished
        future, which would deadlock the non-reentrant lock).
        """
        with self._lock:
            existing = self._inflight.get(name)
            if existing is not None and not existing.done():
                logger.info(
                    "f2dc regen coalesced for %s (existing future in-flight, "
                    "trigger=%s will piggy-back)",
                    name, trigger,
                )
                return existing
            future = self._executor.submit(self._run_blocking, name, trigger)
            self._inflight[name] = future
        future.add_done_callback(
            lambda _f, n=name, fut=future: self._drop_inflight(n, fut)
        )
        return future

    def _drop_inflight(self, name: str, fut: "Future[BuildStatus]") -> None:
        with self._lock:
            current = self._inflight.get(name)
            if current is fut:
                self._inflight.pop(name, None)

    def shutdown(self, *, wait: bool = False) -> None:
        """Cancel in-flight builds (best-effort) and stop accepting new ones."""
        self._executor.shutdown(wait=wait, cancel_futures=not wait)

    # ----- Internal blocking runner ----------------------------------------

    def _run_blocking(self, name: str, trigger: str) -> BuildStatus:
        started = datetime.now(timezone.utc)
        status = BuildStatus(
            name=name, state="running", started_at=started, trigger=trigger
        )
        self._set_status(status)

        # 1. Open a build row + flip last_status.
        build_id = self._db_open_build(name, started, trigger)
        status.build_id = build_id

        try:
            project_root = self._resolve_project_root(name)
            site = report_site_dir(name)
            site.mkdir(parents=True, exist_ok=True)

            # 2. Delegate to the single per-project compile
            #    engine. ``compile()`` runs ``dbt deps`` + ``dbt parse``
            #    exactly once, produces ``target/manifest.json`` +
            #    ``target/run_results.json`` + ``target/sources.json``,
            #    and bumps every downstream cache prefix on success.
            # ``compile`` is the function re-exported from
            # ``app.dbt_engine``; calling ``.compile(...)`` on it would
            # raise ``AttributeError: 'function' object has no
            # attribute 'compile'``. Import as the canonical function
            # name and call it directly.
            from app.dbt_engine import compile as _dbt_compile_fn

            compile_result = _dbt_compile_fn(
                name,
                project_root=project_root,
            )
            if not compile_result.ok:
                raise RegenerationError(
                    compile_result.error or "dbt compile failed"
                )

            # 3. f2dc build — refresh ``catalog.json`` when missing
            #    (fail-soft) and make sure the final ``manifest.json``
            #    carries compiled SQL (dbt 1.12 lesson: earlier steps can
            #    overwrite the manifest with an uncompiled copy).
            self._refresh_catalog_and_compile(name, project_root)

            # 4. Build the catalog payload + api/v1 tree in-process
            #    (``app.f2dc_engine`` — the dbdocs-derived generator; no
            #    upstream subprocess, no warehouse calls).
            summary = self._build_site(
                name,
                project_root,
                site,
                build_id=build_id,
                trigger=trigger,
            )

            # 5. Refresh the registry's summary metric columns on the row.
            manifest = _safe_read_json(manifest_path(name))
            model_count = _count_models(manifest)
            column_count = _count_columns(manifest)
            has_erd = bool(summary.get("erd_edges"))
            size_bytes = _dir_size_bytes(site)
            self._db_update_metrics(
                name,
                model_count=model_count,
                column_count=column_count,
                has_erd=has_erd,
                size_bytes=size_bytes,
            )

            # 6. Final DB updates.
            finished = datetime.now(timezone.utc)
            self._db_close_build(build_id, finished, status="success", error=None)
            self._db_mark_finished(name, status="success", error=None)

            status.state = "success"
            status.finished_at = finished
            status.error = None
            self._set_status(status)
            logger.info(
                "catalog regeneration ok: %s (build_id=%s, models=%d, bytes=%d)",
                name, build_id, model_count, size_bytes,
            )
            return status

        except RegenerationError as exc:
            finished = datetime.now(timezone.utc)
            err = str(exc)
            self._db_close_build(build_id, finished, status="error", error=err)
            self._db_mark_finished(name, status="error", error=err)
            status.state = "error"
            status.finished_at = finished
            status.error = err
            self._set_status(status)
            logger.warning(
                "catalog regeneration failed: %s (build_id=%s) %s",
                name, build_id, err,
            )
            return status

        except Exception as exc:  # noqa: BLE001
            finished = datetime.now(timezone.utc)
            err = f"unexpected error: {exc!r}"
            self._db_close_build(build_id, finished, status="error", error=err)
            self._db_mark_finished(name, status="error", error=err)
            status.state = "error"
            status.finished_at = finished
            status.error = err
            self._set_status(status)
            logger.exception(
                "catalog regeneration crashed: %s (build_id=%s)", name, build_id
            )
            return status

    # ----- Subprocess helpers -----------------------------------------------

    def _resolve_project_root(self, name: str) -> Path:
        root = PROJECTS_ROOT / name
        if not (root / "dbt_project.yml").exists():
            raise RegenerationError(
                f"no dbt project at {root} (missing dbt_project.yml)"
            )
        return root

    def _refresh_catalog_and_compile(self, name: str, project_root: Path) -> None:
        """Fail-soft ``catalog.json`` refresh + guaranteed compiled manifest.

        Two dbt steps, mirroring the f2dq pipeline's step discipline:

        * ``dbt docs generate`` — only when ``target/catalog.json`` is
          missing (first build for the project). ``allow_failure=True``:
          a warehouse outage must not sink the catalog build — column
          lineage simply degrades to manifest-declared columns. NOTE this
          is the *build* path (``POST /regenerate``); the iframe serving
          path never shells out to dbt at all.
        * ``dbt compile`` — always last, because earlier dbt steps can
          overwrite ``target/manifest.json`` with an UNCOMPILED copy (dbt
          1.12 lesson from the f2dq build) and the site needs
          ``compiled_code`` for column-level lineage. NOTE an earlier
          revision ran ``--exclude package:f2dq`` here
          ("its models call ``run_query`` at render time") — that
          exclusion was STALE and cost the 26 quality-package models all
          their column-lineage edges (158 instead of 252): a plain compile
          of the whole project succeeds, and ``run_query`` at compile time
          is acceptable. Do not re-add the exclude. ``allow_failure=True``:
          a warehouse outage must degrade column lineage to
          manifest-declared columns, not sink the catalog build.
        """
        from app.dbt_engine.compile import DbtStep, run_dbt_steps

        steps: list[DbtStep] = []
        if not (project_root / "target" / "catalog.json").is_file():
            steps.append(
                DbtStep(
                    name="docs_generate",
                    args=["docs", "generate"],
                    allow_failure=True,
                )
            )
        steps.append(
            DbtStep(
                name="compile_for_catalog",
                args=["compile"],
                allow_failure=True,
            )
        )
        results = run_dbt_steps(
            project_dir=project_root, steps=steps, project_name=name
        )
        for res in results:
            if not res.ok and not res.allow_failure:
                raise RegenerationError(
                    res.error or f"dbt step {res.name} failed (rc={res.returncode})"
                )

    def _build_site(
        self,
        name: str,
        project_root: Path,
        out_dir: Path,
        *,
        build_id: Optional[int],
        trigger: str,
    ) -> dict[str, Any]:
        """Build the f2dc data payload + ``api/v1`` tree via ``app.f2dc_engine``.

        The engine is in-app (``app/f2dc_engine``) — no governance tree, no
        upstream subprocess, no warehouse calls. Output lands in the shared
        reports PVC (``/data/reports/<name>/f2dc/``): ``f2dc-data.json``,
        ``f2dc-data.json.gz`` and the static ``api/v1/`` REST tree.
        """
        from app.f2dc_engine.generate import generate as generate_f2dc

        result = generate_f2dc(
            project_root,
            out_dir,
            project_name=name,
            build_info={"build_id": build_id, "trigger": trigger},
            erd_enabled=self._db_erd_enabled(name),
        )
        if not result.ok:
            raise RegenerationError(result.error or "f2dc generate failed")
        return result.summary

    def _run_subprocess(
        self,
        cmd: list[str],
        *,
        cwd: Path,
        stage: str,
        timeout: int = 1800,
    ) -> subprocess.CompletedProcess[str]:
        """Run ``cmd`` in ``cwd`` and raise ``RegenerationError`` on non-zero exit.

        ``timeout`` defaults to 30 min — dbt + dbdocs runs against BigQuery
        can easily take 20 min on cold starts. Logs stdout/stderr on
        failure so the operator can see *which* dbt model blew up.

        ``HOME`` is overridden to ``/tmp/f2dc-home/<name>`` because:
          * dbdocs writes ``~/.dbdocs/`` for analytics cookies.
          * dbt writes ``~/.dbt/profiles.yml`` fallback lookups there.
          * The pod is ``readOnlyRootFilesystem: true`` so ``/home/cp`` is
            RO and those writes fail.
        We isolate per-project so two parallel regens don't share state.
        The ``f2dq-home`` sibling directory already exists; ``f2dc-home``
        is the mirror with the same semantics.
        """
        home_dir = Path("/tmp/f2dc-home") / cwd.name
        try:
            home_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        logger.info("[%s] running: %s (cwd=%s)", stage, " ".join(cmd), cwd)
        env = {
            **os.environ,
            "PYTHONUNBUFFERED": "1",
            "HOME": str(home_dir),
            "XDG_CACHE_HOME": str(home_dir / ".cache"),
            # Add dbt-duckdb (installed to /tmp/dbt-user via
            # ``pip install --target`` in the smoke-test harness so the
            # read-only root FS stays untouched). ``dbt`` invokes its
            # adapters as a normal Python import, so the path must be
            # in ``PYTHONPATH`` for the subprocess to find it. We keep
            # the parent process's existing PYTHONPATH (uv-installed
            # site-packages for dbt-core, dbdocs, etc.) and just *append*
            # the user-installed duckdb adapter.
            "PYTHONPATH": os.environ.get("PYTHONPATH", "") + ":/tmp/dbt-user/lib/python3.12/site-packages",
        }
        try:
            completed = subprocess.run(
                cmd,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise RegenerationError(
                f"{stage} timed out after {timeout}s"
            ) from exc
        if completed.returncode != 0:
            tail = (completed.stderr or completed.stdout or "").strip().splitlines()
            snippet = "\n".join(tail[-30:]) if tail else "(no output)"
            raise RegenerationError(
                f"{stage} failed (rc={completed.returncode}):\n{snippet}"
            )
        return completed

    # ----- DB helpers (sync, runner thread has no event loop) -------------

    def _db_open_build(
        self, name: str, started: datetime, trigger: str
    ) -> Optional[int]:
        """Create the ``CatalogBuild`` row + flip ``last_status='running'``.

        Returns the new build's ``id`` (or ``None`` if the project isn't
        registered — in that case the caller will surface a clean error).
        """
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                row = (
                    session.execute(
                        select(CatalogProject).where(CatalogProject.name == name)
                    )
                ).scalar_one_or_none()
                if row is None:
                    return None
                # Flip last_status on the project row
                session.execute(
                    update(CatalogProject)
                    .where(CatalogProject.id == row.id)
                    .values(
                        last_status="running",
                        last_error=None,
                        last_build_at=started,
                    )
                )
                build = CatalogBuild(
                    project_id=row.id,
                    started_at=started,
                    status="running",
                    trigger=trigger,
                )
                session.add(build)
                session.commit()
                session.refresh(build)
                return build.id
        except Exception:  # noqa: BLE001
            logger.exception("could not open CatalogBuild row for %s", name)
            return None

    def _db_close_build(
        self,
        build_id: Optional[int],
        finished: datetime,
        *,
        status: str,
        error: Optional[str],
    ) -> None:
        if build_id is None:
            return
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                session.execute(
                    update(CatalogBuild)
                    .where(CatalogBuild.id == build_id)
                    .values(
                        status=status,
                        finished_at=finished,
                        error_message=error,
                    )
                )
                session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("could not close CatalogBuild row id=%s", build_id)

    def _db_mark_finished(
        self, name: str, *, status: str, error: Optional[str]
    ) -> None:
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                session.execute(
                    update(CatalogProject)
                    .where(CatalogProject.name == name)
                    .values(last_status=status, last_error=error)
                )
                session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("could not mark CatalogProject finished for %s", name)

    def _db_erd_enabled(self, name: str) -> bool:
        """The project's ERD switch; defaults to on when the row can't be read."""
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                value = session.execute(
                    select(CatalogProject.erd_enabled).where(CatalogProject.name == name)
                ).scalar_one_or_none()
        except Exception:  # noqa: BLE001
            logger.exception("could not read erd_enabled for %s; building the ERD", name)
            return True
        return value is not False

    def _db_update_metrics(
        self,
        name: str,
        *,
        model_count: int,
        column_count: int,
        has_erd: bool,
        size_bytes: int,
    ) -> None:
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                session.execute(
                    update(CatalogProject)
                    .where(CatalogProject.name == name)
                    .values(
                        model_count=model_count,
                        column_count=column_count,
                        has_erd=has_erd,
                        last_built_size_bytes=size_bytes,
                    )
                )
                session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("could not update CatalogProject metrics for %s", name)


# ---------------------------------------------------------------------------
# Errors / module singleton
# ---------------------------------------------------------------------------

class RegenerationError(RuntimeError):
    """Raised by the runner when a subprocess returns non-zero."""


_runner: Optional[CatalogRegenerationRunner] = None
_runner_lock = threading.Lock()


def get_runner() -> CatalogRegenerationRunner:
    global _runner
    if _runner is None:
        with _runner_lock:
            if _runner is None:
                _runner = CatalogRegenerationRunner()
    return _runner


def reset_runner_for_tests() -> None:  # pragma: no cover
    """Drop the singleton — used by pytest fixtures only."""
    global _runner
    with _runner_lock:
        if _runner is not None:
            _runner.shutdown(wait=False)
        _runner = None