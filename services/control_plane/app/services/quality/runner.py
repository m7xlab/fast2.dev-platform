"""F2DQ regeneration runner.

A single in-process call against the f2dq engine at
``app.f2dq_engine.generate.generate()``.

The runner still owns a small thread pool (max 2 concurrent runs per
process) and the same in-memory status dict keyed by project name. The
DB columns ``QualityProject.last_status`` / ``last_run_at`` /
``last_error`` mirror the same state for ops who hit Postgres directly;
the in-memory copy is the authoritative source of truth for the SPA's
poll loop.

``regenerate()`` is intentionally synchronous; it returns once the run
finishes so the API caller can render "OK" / "ERROR" without a second
round-trip.

DB writes happen on the **sync** SQLAlchemy engine (psycopg2) because the
runner thread is *outside* the FastAPI event loop - calling
``asyncio.run`` on a new loop raises ``RuntimeError: got Future attached
to a different loop`` when the existing ``asyncpg`` engine is shared
across loops.
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models.quality import QualityProject, QualityRun
from app.services.quality.waiting import (
    WAITING_STATUS,
    detect_missing_object,
    waiting_message,
)
from app.services.quality.registry import (
    PROJECTS_ROOT,
    compute_summary_counts,
    reports_dir,
)

logger = logging.getLogger("control_plane.f2dq.runner")


def _quality_package_installed(project_root: Path) -> bool:
    """True when ``dbt_packages/`` has a detectable f2dq package."""
    try:
        from app.f2dq_engine.utils import detect_namespace

        detect_namespace(project_root)
        return True
    except (FileNotFoundError, RuntimeError, OSError):
        return False


# ---------------------------------------------------------------------------
# Sync DB engine for runner writes (separate from the async FastAPI engine)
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
class RunStatus:
    name: str
    state: str  # idle|running|success|error|waiting_for_data
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    error: Optional[str] = None
    run_id: Optional[int] = None
    trigger: str = "manual"

    def to_dict(self) -> dict[str, Any]:
        # Emit both ``state`` (canonical runner field) and ``status``
        # (SPA / QualityProject.last_status naming) so pollers that
        # read either key keep working.
        return {
            "name": self.name,
            "state": self.state,
            "status": self.state,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "error": self.error,
            "run_id": self.run_id,
            "trigger": self.trigger,
        }


# ---------------------------------------------------------------------------
# Runner singleton
# ---------------------------------------------------------------------------

class RegenerationRunner:
    """Run f2dq regenerations on a small thread pool (clean engine).

    A single instance owns the pool so multiple API calls don't
    accidentally spin up ten concurrent generations. ``max_workers=2``
    is deliberately small: the engine is in-process and CPU-light, but
    the JSON write fan-out can spike a single filesystem, so two
    concurrent projects is plenty for a one-replica deployment.

    Per-project in-flight coalescing: ``regenerate()`` keeps
    a small dict of in-flight futures keyed by project name so a
    second trigger while one run is active returns the **same** future
    instead of starting a parallel pipeline. Without the coalesce the
    UI Run now + cron + CI-sync-after-materialise race produced 2-3
    concurrent dbt invocations per click (each its own
    "Found N models" block) and let one engine overwrite another
    engine's artefacts mid-flight. With coalesce the second click
    just attaches to the first run — dbt fires once, the SPA's
    poller sees a single state transition, and the on-disk artefacts
    land coherently.
    """

    def __init__(self, max_workers: int = 2) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="f2dq-runner",
        )
        self._statuses: dict[str, RunStatus] = {}
        self._lock = threading.Lock()
        # project_name -> Future for the currently-running regen.
        # Populated by ``regenerate()`` and cleared by an
        # ``add_done_callback`` once the future completes so the next
        # click after success/error starts a fresh run cleanly.
        self._inflight: dict[str, "Future[RunStatus]"] = {}

    def get_status(self, name: str) -> RunStatus:
        with self._lock:
            return self._statuses.setdefault(name, RunStatus(name=name, state="idle"))

    def list_statuses(self) -> list[RunStatus]:
        with self._lock:
            return list(self._statuses.values())

    def _set_status(self, status: RunStatus) -> None:
        with self._lock:
            self._statuses[status.name] = status

    def regenerate(
        self,
        name: str,
        *,
        trigger: str = "manual",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> "Future[RunStatus]":
        """Submit a regeneration; return a Future that resolves to the final status.

        If a regeneration for ``name`` is already in flight
        (any trigger source: manual, cron, ci, legacy_run), return the
        existing Future so the new caller observes the same state
        transition. ``future.result()`` on the caller side keeps
        working unchanged — it returns the status dict the original
        run produced.

        Implementation note: the ``_inflight`` slot is registered
        *before* ``add_done_callback`` is attached so a fast-failing
        second call observes the existing future instead of spawning a
        parallel pipeline, and the callback is attached **after** the
        lock is released — Python's ``Future.add_done_callback``
        synchronously fires the callback when the future is already
        finished (which happens on the very fast stub path), so
        attaching it under the lock would re-enter the same
        non-reentrant ``Lock`` and deadlock.
        """
        with self._lock:
            existing = self._inflight.get(name)
            if existing is not None and not existing.done():
                logger.info(
                    "f2dq regen coalesced for %s (existing future in-flight, "
                    "trigger=%s will piggy-back)",
                    name, trigger,
                )
                return existing
            future = self._executor.submit(
                self._run_blocking,
                name,
                trigger,
                start_date,
                end_date,
                interval,
            )
            self._inflight[name] = future
        # Attach the cleanup callback outside the lock. ``self._lock``
        # is non-reentrant; ``add_done_callback`` may invoke the
        # callback synchronously when the future is already finished,
        # which would otherwise deadlock against ``with self._lock:``
        # in ``_drop_inflight``.
        future.add_done_callback(
            lambda _f, n=name, fut=future: self._drop_inflight(n, fut)
        )
        return future

    def _drop_inflight(self, name: str, fut: "Future[RunStatus]") -> None:
        with self._lock:
            current = self._inflight.get(name)
            if current is fut:
                self._inflight.pop(name, None)

    def shutdown(self, *, wait: bool = False) -> None:
        """Cancel in-flight runs (best-effort) and stop accepting new ones."""
        self._executor.shutdown(wait=wait, cancel_futures=not wait)

    def _run_blocking(
        self,
        name: str,
        trigger: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> RunStatus:
        started = datetime.now(timezone.utc)
        status = RunStatus(
            name=name, state="running", started_at=started, trigger=trigger
        )
        self._set_status(status)

        run_id = self._db_open_run(name, started, trigger)
        status.run_id = run_id

        try:
            project_root = PROJECTS_ROOT / name
            reports_root = reports_dir(name)

            # Single-compile contract: a cron regen does not shell
            # out to ``dbt`` here; it delegates to the
            # shared ``app.dbt_engine.compile.compile`` action which
            # runs ``dbt deps`` + ``dbt parse`` exactly once and bumps
            # every downstream cache prefix on success. If the manifest
            # is already fresh the call returns ok=True in <100ms (just
            # a target/ stat walk) so this is also the canonical
            # "refresh cache" path for the API.
            # Import the *function* directly (not via ``from
            # app.dbt_engine import compile`` which would bind the
            # function in the local scope and then trip
            # ``AttributeError: 'function' object has no attribute
            # 'compile'`` when callers do ``_dbt_compile_fn.compile``).
            # The previous bug form was
            # ``from app.dbt_engine import compile as _dbt_compile`` +
            # ``_dbt_compile.compile(...)`` which evaluates to
            # ``<func>.compile(...)``.
            from app.dbt_engine.compile import compile as _dbt_compile_fn

            # Skip ``dbt deps`` only when a quality package is already
            # installed under ``dbt_packages/``. CI sync materialize
            # strips that tree and reinstalls via the sync-path compile
            # (skip_deps=False); cron/manual regen must still run deps
            # when packages.yml changed or the tree
            # is missing — otherwise detect_namespace fails silently
            # downstream. Avoid unconditional deps: a broken ``local:``
            # relative path under /data/projects used to 500 every regen.
            skip_deps = _quality_package_installed(project_root)
            compile_result = _dbt_compile_fn(
                name, project_root=project_root, skip_deps=skip_deps
            )
            if not compile_result.ok:
                raise RegenerationError(
                    compile_result.error or "dbt compile failed"
                )

            # engine.generate() runs the full dbt pipeline
            # in-process: dbt deps, dbt run --select package:<ns>,
            # and the four dbt run-operation macros that write the
            # JSON artefacts. The engine verifies the f2dq package is
            # installed.
            # Read-only pipeline. We only run ``dbt deps``
            # (to install the f2dq dbt package) and ``dbt docs
            # generate`` (refreshes target/manifest.json without
            # touching the warehouse). We do NOT run ``dbt run`` /
            # ``dbt run-operation``: those write to BigQuery and
            # need a proper warehouse credential round-trip, which
            # is out of scope for the safe control-plane regen path.
            # The engine still produces a metadata.json + a fresh
            # dbt_manifest.json so the SPA can render the picker,
            # and stub JSON artefacts so the SPA doesn't 404.
            from app.f2dq_engine import generate as _f2dq_generate
            gen_kwargs: dict[str, Any] = {
                "project_dir": project_root,
                "reports_dir": reports_root,
                # Safe CP path: no dbt run/build/test of user models.
                # Export macros + docs generate only.
                "skip_dbt_run": True,
                "skip_docs_generate": False,
                "table_samples": self._db_table_samples_enabled(name),
            }
            if start_date:
                gen_kwargs["start_date"] = start_date
            if end_date:
                gen_kwargs["end_date"] = end_date
            if interval:
                gen_kwargs["interval"] = interval
            result = _f2dq_generate.generate(**gen_kwargs)

            if not result.ok:
                missing = detect_missing_object(
                    f"{result.error or ''}\n{getattr(result, 'log_tail', '') or ''}"
                )
                if missing is not None:
                    return self._finish_waiting(name, run_id, status, missing)
                raise RegenerationError(result.error or "f2dq generate failed")

            # Refresh the row's summary metric columns from the fresh
            # report JSONs (mirrors the f2dc runner's metrics step) so the
            # DB-backed list/detail counts update right after a run —
            # they'd otherwise stay stale until the next boot's background
            # metrics refresh.
            self._db_update_metrics(name)
            self._refresh_report_cache(name)
            self._notify_new_alerts(name)

            finished = datetime.now(timezone.utc)
            self._db_close_run(run_id, finished, status="success", error=None)
            self._db_mark_finished(name, status="success", error=None)

            status.state = "success"
            status.finished_at = finished
            status.error = None
            self._set_status(status)
            logger.info("regeneration ok: %s (run_id=%s)", name, run_id)
            return status

        except RegenerationError as exc:
            finished = datetime.now(timezone.utc)
            err = str(exc)
            self._db_close_run(run_id, finished, status="error", error=err)
            self._db_mark_finished(name, status="error", error=err)
            status.state = "error"
            status.finished_at = finished
            status.error = err
            self._set_status(status)
            logger.warning("regeneration failed: %s (run_id=%s) %s", name, run_id, err)
            return status

        except Exception as exc:  # noqa: BLE001
            finished = datetime.now(timezone.utc)
            err = f"unexpected error: {exc!r}"
            self._db_close_run(run_id, finished, status="error", error=err)
            self._db_mark_finished(name, status="error", error=err)
            status.state = "error"
            status.finished_at = finished
            status.error = err
            self._set_status(status)
            logger.exception("regeneration crashed: %s (run_id=%s)", name, run_id)
            return status

    def _finish_waiting(
        self,
        name: str,
        run_id: Optional[int],
        status: RunStatus,
        missing: str,
    ) -> RunStatus:
        """Close the run as ``waiting_for_data``: no notifications, reports kept."""
        finished = datetime.now(timezone.utc)
        msg = waiting_message(missing)
        self._db_close_run(run_id, finished, status=WAITING_STATUS, error=msg)
        self._db_mark_finished(name, status=WAITING_STATUS, error=msg)
        status.state = WAITING_STATUS
        status.finished_at = finished
        status.error = msg
        self._set_status(status)
        logger.info("f2dq tables not built yet for %s (missing=%s)", name, missing or "?")
        return status

    # ----- DB helpers (sync, runner thread has no event loop) -------------

    def _db_table_samples_enabled(self, name: str) -> bool:
        """Admin switch for sample rows. A failed lookup counts as disabled: never export by mistake."""
        try:
            with _get_sync_session_factory()() as session:
                value = session.execute(
                    select(QualityProject.table_samples_enabled).where(QualityProject.name == name)
                ).scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001
            logger.warning("table samples switch lookup failed for %s: %s", name, exc)
            return False
        return True if value is None else bool(value)

    def _db_open_run(
        self, name: str, started: datetime, trigger: str
    ) -> Optional[int]:
        """Create the ``QualityRun`` row + flip ``last_status='running'``."""
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                row = (
                    session.execute(
                        select(QualityProject).where(QualityProject.name == name)
                    )
                ).scalar_one_or_none()
                if row is None:
                    return None
                session.execute(
                    update(QualityProject)
                    .where(QualityProject.id == row.id)
                    .values(
                        last_status="running",
                        last_error=None,
                        last_run_at=started,
                    )
                )
                run = QualityRun(
                    project_id=row.id,
                    started_at=started,
                    status="running",
                    trigger=trigger,
                )
                session.add(run)
                session.commit()
                session.refresh(run)
                return run.id
        except Exception:  # noqa: BLE001
            logger.exception("could not open QualityRun row for %s", name)
            return None

    def _db_close_run(
        self,
        run_id: Optional[int],
        finished: datetime,
        *,
        status: str,
        error: Optional[str],
    ) -> None:
        if run_id is None:
            return
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                session.execute(
                    update(QualityRun)
                    .where(QualityRun.id == run_id)
                    .values(
                        status=status,
                        finished_at=finished,
                        error_message=error,
                    )
                )
                session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("could not close QualityRun row id=%s", run_id)

    def _db_mark_finished(
        self, name: str, *, status: str, error: Optional[str]
    ) -> None:
        factory = _get_sync_session_factory()
        try:
            with factory() as session:
                session.execute(
                    update(QualityProject)
                    .where(QualityProject.name == name)
                    .values(last_status=status, last_error=error)
                )
                session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("could not mark QualityProject finished for %s", name)

    def _notify_new_alerts(self, name: str) -> None:
        """Send webhook / email notifications for alerts not delivered yet.

        Best-effort: ``notify_new_alerts`` never raises, and the extra guard
        keeps an import-time failure from breaking the regeneration.
        """
        try:
            from app.services.quality.notifications import notify_new_alerts

            notify_new_alerts(name, _get_sync_session_factory())
        except Exception:  # noqa: BLE001
            logger.exception("f2dq notifications skipped for %s", name)

    def _refresh_report_cache(self, name: str) -> None:
        """Replace the cached report JSONs with the ones this run wrote.

        The project pages read reports through the cache, so a scheduled
        run that skipped this step kept serving the previous run's data.
        """
        try:
            from app.routers.f2dq import _get_cache, _write_through_project

            cache = _get_cache()
            cache.invalidate_project(name)
            _write_through_project(name, cache=cache)
        except Exception:  # noqa: BLE001
            logger.exception("could not refresh f2dq report cache for %s", name)

    def _db_update_metrics(self, name: str) -> None:
        """Persist alert / drift / test counts after a successful regen.

        Mirrors ``app.services.catalog.runner._db_update_metrics`` — the    list/detail endpoints serve these DB columns, so a completed run    must refresh them. Best-effort: a DB hiccup is logged, never fatal.
        """
        factory = _get_sync_session_factory()
        try:
            alert_count, schema_drift_count, test_count = compute_summary_counts(name)
            with factory() as session:
                session.execute(
                    update(QualityProject)
                    .where(QualityProject.name == name)
                    .values(
                        alert_count=alert_count,
                        schema_drift_count=schema_drift_count,
                        test_count=test_count,
                    )
                )
                session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("could not update QualityProject metrics for %s", name)


# ---------------------------------------------------------------------------
# Errors / module singleton
# ---------------------------------------------------------------------------

class RegenerationError(RuntimeError):
    """Raised by the runner when the engine reports a non-ok result."""


_runner: Optional[RegenerationRunner] = None
_runner_lock = threading.Lock()


def get_runner() -> RegenerationRunner:
    global _runner
    if _runner is None:
        with _runner_lock:
            if _runner is None:
                _runner = RegenerationRunner()
    return _runner


def reset_runner_for_tests() -> None:  # pragma: no cover
    """Drop the singleton - used by pytest fixtures only."""
    global _runner
    with _runner_lock:
        if _runner is not None:
            _runner.shutdown(wait=False)
        _runner = None