"""F2DQ (fast2.dev Data Quality) project registry.

Walks ``/data/projects/`` on startup and keeps the ``f2dq_projects`` table
in sync with the filesystem. A subdirectory is enrolled only when it
contains a ``dbt_project.yml`` **and** a truthy ``DATA_QUALITY`` flag in
``dbt_airflow_variables.yml`` (see
:mod:`app.services.quality.eligibility`). Projects without the flag are
never listed on ``/f2dq``.

Rows are created with sane defaults (``enabled=True``,
``cron="0 6 * * *"``, ``last_status="never"``). Listing stays cheap —
summary artefacts only; no dbt run / generate on list.

If a row exists but the directory disappeared, the registry row is
**purged** (hard-delete of the DB entry + optional reports dir) so mock
orphans like ``sample-dbt-proj`` do not linger. If the directory still
exists but ``DATA_QUALITY`` is no longer truthy, the row is soft-disabled
(``enabled=False``) and hidden from the picker; use
:meth:`ProjectRegistry.unenroll` for explicit removal.

Reading the per-project JSON outputs (``overview.json``, ``monitored.json``,
``tests_history.json``) is done lazily by the helpers below — they never
block startup, and they tolerate missing files (the project may have
never been regenerated).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from sqlalchemy import select

from app.services.shared.paths import safe_join, safe_name
from app.db import SessionLocal
from app.models.quality import QualityProject
from app.services.quality.eligibility import is_data_quality_enrolled

logger = logging.getLogger("control_plane.quality.registry")


# ---------------------------------------------------------------------------
# Filesystem layout constants
# ---------------------------------------------------------------------------

# Root of the dbt-project workspace. Mounted RWX (or RWO if single-replica)
# from the platform's shared volume. Each immediate subdirectory is one
# project: ``<root>/<name>/dbt_project.yml``.
#
# Env vars keep the legacy ``F2QA_`` prefix for back-compat with operators
# who already set them. New code SHOULD prefer ``F2DQ_``; the old
# keys are read as fallbacks below.
PROJECTS_ROOT: Path = Path(
    os.getenv("F2DQ_PROJECTS_ROOT")
    or os.getenv("F2QA_PROJECTS_ROOT")
    or "/data/projects"
)

# Root of the f2dq JSON outputs. Each project gets a subdirectory:
# ``<reports>/<name>/overview.json`` etc. Mounted RWX alongside the projects
# directory so the runner can write back without re-running dbt.
REPORTS_ROOT: Path = Path(
    os.getenv("F2DQ_REPORTS_ROOT")
    or os.getenv("F2QA_REPORTS_ROOT")
    or "/data/reports"
)

# JSON output files produced by the f2dq engine.
REPORT_FILES: tuple[str, ...] = (
    "overview.json",
    "metadata.json",
    "tests_history.json",
    "table_samples.json",
    "monitored.json",
    "dbt_manifest.json",
    "alerts.json",
    "schema_changes.json",
    # ``tables_index.json`` is the pre-aggregated row
    # per model that the SPA TablesPage reads on first render. It was
    # added to the engine's output set but not to this allow-list, so
    # the ``/api/f2dq/projects/<name>/tables_index`` route 400'd with
    # "unknown report file". Engine writes it; include it here so the
    # router validates it as a known artefact and the cache layer
    # write-throughs it on regen.
    "tables_index.json",
)

# Cheap files only — used by ``list_projects`` / summary counts.
# Never include ``overview.json`` (~1.4 MB) or ``dbt_manifest.json``
# (~1.4 MB): parsing those on every picker/home refresh starves the
# single uvicorn worker under the pod CPU limit.
SUMMARY_REPORT_FILES: tuple[str, ...] = (
    "alerts.json",
    "tests_history.json",
    "tables_index.json",
    "monitored.json",
    "metadata.json",
)


@dataclass
class ProjectSummary:
    """Lightweight view returned by ``list_projects()``.

    All counts default to 0 so the SPA can render the grid even when no
    f2dq output has ever been generated for the project (the
    ``last_status`` will be ``"never"`` in that case).
    """

    name: str
    path: str
    last_run_at: Optional[datetime]
    last_status: str
    last_error: Optional[str]
    enabled: bool
    cron: str
    # Schedule switch (independent of the ``enabled`` enrollment flag).
    # ``False`` → no cron job, manual "Run now" only.
    schedule_enabled: bool = True
    # ``False`` → sample rows are neither exported nor served (admin switch).
    table_samples_enabled: bool = True
    alert_count: int = 0
    schema_drift_count: int = 0
    test_count: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "path": self.path,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "enabled": self.enabled,
            "cron": self.cron,
            "schedule_enabled": self.schedule_enabled,
            "table_samples_enabled": self.table_samples_enabled,
            "alert_count": self.alert_count,
            "schema_drift_count": self.schema_drift_count,
            "test_count": self.test_count,
        }
        waiting = self.last_status == "waiting_for_data"
        d["waiting_for_data"] = waiting
        d["status_message"] = self.last_error if waiting else None
        d.update(self.extra)
        return d


# ---------------------------------------------------------------------------
# Helpers (filesystem reads — never touch the DB)
# ---------------------------------------------------------------------------

def reports_dir(project: str) -> Path:
    return REPORTS_ROOT / project


def _safe_read_json(path: Path) -> Any:
    """Read JSON from ``path``; return None on missing/corrupt files.

    Artefacts may be lists (``alerts.json``, ``overview.json``,
    ``monitored.json``, ``tests_history.json``) or dicts
    (``tables_index.json``, ``metadata.json``) — never assume a dict.
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("could not parse %s: %s", path, exc)
        return None


def _count_alerts(alerts_doc: Any) -> int:
    """Count alerts from ``alerts.json``.

    Live f2dq exports use a **flat list** of alert rows
    (``[{type, model, message, ...}, ...]``). Older shapes wrap the
    same rows in a dict (``{"anomaly": [...], "schema_change": [...]}``).
    Both must yield a non-zero count when data exists — previously only
    the dict branch was handled, so ProjectCard always showed Alerts 0.
    """
    if isinstance(alerts_doc, list):
        return len(alerts_doc)
    if not isinstance(alerts_doc, dict):
        return 0
    total = 0
    for value in alerts_doc.values():
        if isinstance(value, list):
            total += len(value)
    return total


def _count_open_alerts(alerts_doc: Any, tests_doc: Any) -> int:
    """Alert count shown everywhere in the console.

    Anomalies and schema changes from ``alerts.json`` plus every test whose
    latest run failed or warned. ``alerts.json`` repeats a failing test once
    per run (and omits warnings), so its ``test`` rows are replaced by the
    latest-run view of ``tests_history.json`` when that history exists.
    """
    if not isinstance(alerts_doc, list) or not isinstance(tests_doc, list) or not tests_doc:
        return _count_alerts(alerts_doc)
    non_test = sum(1 for r in alerts_doc if isinstance(r, dict) and r.get("type") != "test")
    latest: dict[tuple, dict] = {}
    for row in tests_doc:
        if not isinstance(row, dict) or not row.get("test_name"):
            continue
        key = (row.get("test_name"), row.get("table_name"), row.get("column_name"))
        prev = latest.get(key)
        if prev is None or str(row.get("run_at") or "") > str(prev.get("run_at") or ""):
            latest[key] = row
    failing = sum(
        1 for r in latest.values()
        if str(r.get("status") or "").lower() in ("fail", "warn", "error")
    )
    return non_test + failing


def _count_schema_drift(monitored_doc: Any) -> int:
    """Schema drift count from a legacy ``monitored.json`` dict shape.

    Prefer :func:`_count_schema_drift_from_reports` which also reads
    ``overview.json`` / ``alerts.json`` / ``tables_index.json``.
    """
    if isinstance(monitored_doc, list):
        # Flat monitored list has no per-row schema_changes in the
        # current export — fall through to 0 so the reports-aware
        # helper can use overview / alerts instead.
        total = 0
        for entry in monitored_doc:
            if not isinstance(entry, dict):
                continue
            nested = entry.get("schema_changes")
            if isinstance(nested, list):
                total += len(nested)
        return total
    if not isinstance(monitored_doc, dict):
        return 0
    for key in ("schema_changes", "schema_drift", "drift"):
        v = monitored_doc.get(key)
        if isinstance(v, list):
            return len(v)
        if isinstance(v, dict):
            return sum(1 for vv in v.values() if isinstance(vv, list) for _ in vv)
    return 0


def _count_schema_drift_from_reports(reports: dict[str, Any]) -> int:
    """Best-effort schema-drift count without requiring overview.json.

    Preference order is deliberately cheap-first:
      1. ``tables_index.json`` pre-aggregated ``schema_change_count``
      2. ``alerts.json`` rows with ``type == "schema_change"``
      3. ``monitored.json`` nesting (legacy)
      4. ``overview.json`` only if the caller already loaded it
         (detail pages) — list endpoints never pass it in.
    """
    tables_index = reports.get("tables_index.json")
    if isinstance(tables_index, dict):
        tables = tables_index.get("tables")
        if isinstance(tables, list):
            total = sum(
                int(t.get("schema_change_count") or 0)
                for t in tables
                if isinstance(t, dict)
            )
            if total:
                return total

    alerts = reports.get("alerts.json")
    if isinstance(alerts, list):
        n = sum(
            1
            for row in alerts
            if isinstance(row, dict) and row.get("type") == "schema_change"
        )
        if n:
            return n
    elif isinstance(alerts, dict):
        sc = alerts.get("schema_change")
        if isinstance(sc, list) and sc:
            return len(sc)

    nested = _count_schema_drift(reports.get("monitored.json"))
    if nested:
        return nested

    overview = reports.get("overview.json")
    if isinstance(overview, list):
        return sum(
            1
            for row in overview
            if isinstance(row, dict) and row.get("type") == "schema_change"
        )
    return 0


def _count_tests(tests_doc: Any) -> int:
    """Count distinct tests in the test history.

    Live export is a **list** (possibly empty) with one row per test per
    run, so a test that ran N times appears N times; count it once by
    ``(test_name, table_name, column_name)``. Older shapes are a dict
    keyed by test name with list values.
    """
    if isinstance(tests_doc, list):
        keys = set()
        for i, row in enumerate(tests_doc):
            if isinstance(row, dict) and row.get("test_name"):
                keys.add((row.get("test_name"), row.get("table_name"), row.get("column_name")))
            else:
                keys.add(("__row__", i, None))
        return len(keys)
    if not isinstance(tests_doc, dict):
        return 0
    total = 0
    for value in tests_doc.values():
        if isinstance(value, list):
            total += len(value)
    return total


def _freshness_summary_from_reports(reports: dict[str, Any]) -> dict[str, Any]:
    """Table count (+ optional freshness) for ``get_project()``.

    Prefers ``tables_index.json`` (small) so detail meta never needs
    to parse multi-MB ``overview.json``.
    """
    tables_index = reports.get("tables_index.json")
    if isinstance(tables_index, dict):
        tables = tables_index.get("tables")
        if isinstance(tables, list):
            freshness_values = [
                float(t["freshness_score"])
                for t in tables
                if isinstance(t, dict) and isinstance(t.get("freshness_score"), (int, float))
            ]
            summary: dict[str, Any] = {"tables": len(tables)}
            if freshness_values:
                summary["freshness_min"] = min(freshness_values)
                summary["freshness_max"] = max(freshness_values)
                summary["freshness_avg"] = sum(freshness_values) / len(freshness_values)
            return summary

    overview = reports.get("overview.json")
    if isinstance(overview, list):
        tables_set = {
            (row.get("table_name") or "").replace("`", "")
            for row in overview
            if isinstance(row, dict) and row.get("table_name")
        }
        return {"tables": len(tables_set)}

    if not isinstance(overview, dict):
        return {"tables": 0}
    candidates: Iterable[Any] = ()
    for key in ("tables", "freshness", "metrics"):
        v = overview.get(key)
        if isinstance(v, dict):
            candidates = v.values()
            break
        if isinstance(v, list):
            candidates = v
            break
    freshness_values: list[float] = []
    tables = 0
    for entry in candidates:
        if not isinstance(entry, dict):
            continue
        tables += 1
        for k in ("freshness_score", "freshness", "score"):
            if k in entry and isinstance(entry[k], (int, float)):
                freshness_values.append(float(entry[k]))
                break
    summary = {"tables": tables}
    if freshness_values:
        summary["freshness_min"] = min(freshness_values)
        summary["freshness_max"] = max(freshness_values)
        summary["freshness_avg"] = sum(freshness_values) / len(freshness_values)
    return summary


def _load_reports(
    project: str,
    *,
    files: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Return a dict of report-file → parsed JSON (None when missing).

    ``files`` defaults to the full ``REPORT_FILES`` set. Pass
    ``SUMMARY_REPORT_FILES`` for list/meta endpoints that must stay
    cheap.
    """
    base = reports_dir(project)
    wanted = files if files is not None else REPORT_FILES
    return {name: _safe_read_json(base / name) for name in wanted}


def compute_summary_counts(project: str) -> tuple[int, int, int]:
    """``(alert_count, schema_drift_count, test_count)`` from the summary reports.

    Reads only ``SUMMARY_REPORT_FILES`` (never overview / dbt_manifest).
    ALWAYS call this via ``asyncio.to_thread`` (post-boot background
    metrics refresh) or from the regen runner's worker thread — the
    list/detail request paths serve the persisted DB columns instead
    (``ProjectSummary`` counts are stale/zero only until the background
    refresh or the next successful regen fills them).
    """
    reports = _load_reports(project, files=SUMMARY_REPORT_FILES)
    return (
        _count_open_alerts(reports.get("alerts.json"), reports.get("tests_history.json")),
        _count_schema_drift_from_reports(reports),
        _count_tests(reports.get("tests_history.json")),
    )


# ---------------------------------------------------------------------------
# Registry class (talks to the DB)
# ---------------------------------------------------------------------------

class ProjectRegistry:
    """Filesystem ↔ DB sync for F2DQ quality projects.

    Use as a module-level singleton: ``registry = ProjectRegistry()`` then
    ``await registry.sync_with_filesystem()`` from the app lifespan. The
    class holds no per-request state — every method opens its own session.
    """

    def __init__(
        self,
        *,
        projects_root: Path = PROJECTS_ROOT,
        reports_root: Path = REPORTS_ROOT,
    ) -> None:
        self.projects_root = projects_root
        self.reports_root = reports_root

    # ----- Filesystem walks --------------------------------------------------

    def scan_filesystem(self, *, enrolled_only: bool = True) -> list[tuple[str, Path]]:
        """Return ``[(project_name, project_path), ...]`` under ``projects_root``.

        A subdirectory is a dbt project iff it contains ``dbt_project.yml``.
        When ``enrolled_only`` is True (default), only projects with a
        truthy ``DATA_QUALITY`` flag are returned — that is the discovery
        gate for ``/f2dq``.
        """
        out: list[tuple[str, Path]] = []
        if not self.projects_root.exists():
            logger.warning(
                "projects root %s does not exist; mount may be missing",
                self.projects_root,
            )
            return out
        for entry in sorted(self.projects_root.iterdir()):
            if not entry.is_dir():
                continue
            if not (entry / "dbt_project.yml").exists():
                continue
            if enrolled_only and not is_data_quality_enrolled(entry):
                logger.debug(
                    "skipping %s — DATA_QUALITY not truthy (or variables missing)",
                    entry.name,
                )
                continue
            out.append((entry.name, entry))
        return out

    def ensure_root_directories(self) -> None:
        """Create ``projects_root`` / ``reports_root`` if missing.

        Called at lifespan startup BEFORE ``sync_with_filesystem`` so an
        empty PVC just yields zero registered projects instead of crashing
        the pod. A loud warning is logged either way because the platform
        operator probably wanted a PV mounted at ``/data``.
        """
        for root, purpose in (
            (self.projects_root, "dbt projects workspace"),
            (self.reports_root, "f2dq reports output"),
        ):
            try:
                root.mkdir(parents=True, exist_ok=True)
                logger.info("f2dq root %s (%s) is writable", root, purpose)
            except OSError as exc:
                logger.warning(
                    "f2dq root %s (%s) is NOT writable: %s — "
                    "check that the PersistentVolume is mounted correctly",
                    root, purpose, exc,
                )

    # ----- DB sync -----------------------------------------------------------

    async def sync_with_filesystem(self) -> dict[str, int]:
        """Reconcile DB rows with the filesystem + ``DATA_QUALITY`` gate.

        * **Add / re-enable** projects that are on disk with truthy
          ``DATA_QUALITY``.
        * **Soft-disable** projects still on disk but without the flag
          (hidden from ``/f2dq``; row kept for audit).
        * **Purge** registry rows whose project directory is gone
          (orphan cleanup for mocks like ``sample-dbt-proj``). Reports
          under ``REPORTS_ROOT/<name>`` are removed with the row; the
          dbt project tree under ``PROJECTS_ROOT`` is never touched here
          (it is already missing).

        Returns a small diff report for the lifespan log, e.g.
        ``{"added": 1, "enabled": 0, "unenrolled": 1, "purged": 1}``.
        """
        fs_enrolled = self.scan_filesystem(enrolled_only=True)
        enrolled_names = {name for name, _ in fs_enrolled}
        # All dbt dirs (including those without DATA_QUALITY) — used to
        # distinguish "flag off" from "directory gone".
        fs_all_names = {
            name for name, _ in self.scan_filesystem(enrolled_only=False)
        }

        diff = {
            "added": 0,
            "enabled": 0,
            "unenrolled": 0,
            "purged": 0,
            "missing": 0,
            "disabled": 0,
        }
        purge_names: list[str] = []

        async with SessionLocal() as session:
            rows = (await session.execute(select(QualityProject))).scalars().all()
            db_by_name = {row.name: row for row in rows}

            # 1. INSERT / re-enable enrolled projects
            for name, path in fs_enrolled:
                if name in db_by_name:
                    row = db_by_name[name]
                    if not row.enabled:
                        row.enabled = True
                        row.last_error = None
                        diff["enabled"] += 1
                    row.path = str(path)
                    continue
                session.add(
                    QualityProject(
                        name=name,
                        path=str(path),
                        last_status="never",
                        cron="0 6 * * *",
                        enabled=True,
                    )
                )
                diff["added"] += 1

            # 2. Soft-disable or purge rows that are no longer enrolled
            for name, row in db_by_name.items():
                if name in enrolled_names:
                    continue
                if name in fs_all_names:
                    # Dir exists but DATA_QUALITY is not truthy.
                    if row.enabled:
                        row.enabled = False
                        row.last_error = (
                            "DATA_QUALITY is not enabled in "
                            "dbt_airflow_variables.yml — hidden from /f2dq"
                        )
                        diff["unenrolled"] += 1
                    else:
                        diff["disabled"] += 1
                    continue
                # Directory gone — purge orphan registry row.
                purge_names.append(name)
                await session.delete(row)
                diff["purged"] += 1
                diff["missing"] += 1

            await session.commit()

        for name in purge_names:
            self._cleanup_reports(name)
            logger.info("purged orphan f2dq registry entry %s", name)

        logger.info("registry sync: %s", diff)
        return diff

    async def update_metrics(
        self,
        name: str,
        *,
        alert_count: int,
        schema_drift_count: int,
        test_count: int,
    ) -> Optional[QualityProject]:
        """Persist the summary metric columns (post-regen / background refresh)."""
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.alert_count = alert_count
            row.schema_drift_count = schema_drift_count
            row.test_count = test_count
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return row

    async def refresh_all_metrics(self) -> dict[str, int]:
        """Recompute + persist the alert / drift / test counts for every row.

        The report-JSON reads run on a worker thread via
        ``asyncio.to_thread`` per project. Called by the post-boot
        background metrics refresh (``app.main.background_metrics_refresh``)
        — never blocks startup and never runs on the request path.

        Returns ``{"refreshed": N, "failed": M}``; a single project    failure is logged and skipped (the next boot refresh retries it).
        """
        async with SessionLocal() as session:
            rows = (await session.execute(select(QualityProject))).scalars().all()
            names = [row.name for row in rows]

        done = failed = 0
        for name in names:
            try:
                alert_count, schema_drift_count, test_count = (
                    await asyncio.to_thread(compute_summary_counts, name)
                )
                await self.update_metrics(
                    name,
                    alert_count=alert_count,
                    schema_drift_count=schema_drift_count,
                    test_count=test_count,
                )
                done += 1
            except Exception:  # noqa: BLE001
                failed += 1
                logger.exception("f2dq metrics refresh failed for %s", name)
        logger.info("f2dq metrics refresh: %d refreshed, %d failed", done, failed)
        return {"refreshed": done, "failed": failed}

    def _cleanup_reports(self, name: str) -> bool:
        """Best-effort delete of ``REPORTS_ROOT/<name>``. Never touches projects."""
        try:
            target = safe_join(self.reports_root, safe_name(name))
        except ValueError:
            return False
        if not target.exists():
            return False
        try:
            shutil.rmtree(target)
            logger.info("removed f2dq reports dir %s", target)
            return True
        except OSError as exc:
            logger.warning("could not remove reports dir %s: %s", target, exc)
            return False

    def _cleanup_project_dir(self, name: str) -> bool:
        """Best-effort delete of ``PROJECTS_ROOT/<name>/`` (the dbt tree).

        Without this the filesystem sync re-enrolls the project on the
        next boot / CI sync while ``DATA_QUALITY`` stays truthy, so
        "Remove" would never stick. Safety: the resolved target must be a
        DIRECT child of the resolved projects root — names like
        ``../evil`` (or a symlinked entry pointing out of the workspace)
        are refused, never followed.
        """
        try:
            root = self.projects_root.resolve()
            target = (self.projects_root / name).resolve()
        except OSError as exc:
            logger.warning("could not resolve project dir for %r: %s", name, exc)
            return False
        if target.parent != root:
            logger.warning(
                "refusing to remove %r: %s is not a direct child of %s",
                name, target, root,
            )
            return False
        if not target.exists():
            return False
        try:
            shutil.rmtree(target)
            logger.info("removed dbt project dir %s", target)
            return True
        except OSError as exc:
            logger.warning("could not remove project dir %s: %s", target, exc)
            return False

    async def unenroll(
        self,
        name: str,
        *,
        purge_reports: bool = True,
    ) -> Optional[dict[str, Any]]:
        """Remove a Quality project from the registry (explicit unenroll).

        * Hard-deletes the ``f2dq_projects`` row (``f2dq_runs`` cascade).
        * Removes ``PROJECTS_ROOT/<name>`` so the filesystem sync cannot
          re-enroll the project on the next boot / CI sync.
        * Optionally removes ``REPORTS_ROOT/<name>`` JSON artefacts.

        Returns a small result dict, or ``None`` if the name was unknown.
        """
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            await session.delete(row)
            await session.commit()

        reports_removed = False
        if purge_reports:
            reports_removed = self._cleanup_reports(name)

        project_tree_deleted = self._cleanup_project_dir(name)

        return {
            "name": name,
            "unenrolled": True,
            "registry_deleted": True,
            "reports_purged": reports_removed,
            "project_tree_deleted": project_tree_deleted,
            "note": (
                "Registry entry and dbt project under /data/projects "
                "removed. The next CI sync re-materialises the project "
                "from the repository (it stays off /f2dq unless "
                "DATA_QUALITY is truthy)."
            ),
        }

    # ----- Read helpers ------------------------------------------------------

    async def list_projects(self) -> list[ProjectSummary]:
        """Return summaries for enrolled, enabled Quality projects only.

        Order: by ``name`` ascending so the SPA grid is deterministic.

        Discovery gate is re-checked at read time (cheap YAML read) so a
        flag flip hides the project without waiting for the next sync.
        Perf: the alert / drift / test counts come from the DB columns
        persisted by the regen runner + the post-boot background metrics    refresh (``refresh_all_metrics``) — no report JSON is parsed here,
        so the endpoint stays flat-DB cheap at 500+ projects. GETs never    trigger generate/regenerate.
        """
        async with SessionLocal() as session:
            rows = (
                await session.execute(select(QualityProject).order_by(QualityProject.name))
            ).scalars().all()
            # Materialise column values so the session can close before
            # we touch the filesystem.
            snapshots = [
                (
                    row.name,
                    row.path,
                    row.last_run_at,
                    row.last_status,
                    row.last_error,
                    row.enabled,
                    row.cron,
                    row.schedule_enabled,
                    row.table_samples_enabled,
                    row.alert_count or 0,
                    row.schema_drift_count or 0,
                    row.test_count or 0,
                )
                for row in rows
            ]

        out: list[ProjectSummary] = []
        for (
            name,
            path,
            last_run_at,
            last_status,
            last_error,
            enabled,
            cron,
            schedule_enabled,
            table_samples_enabled,
            alert_count,
            schema_drift_count,
            test_count,
        ) in snapshots:
            if not enabled:
                continue
            if not is_data_quality_enrolled(path):
                continue
            out.append(
                ProjectSummary(
                    name=name,
                    path=path,
                    last_run_at=last_run_at,
                    last_status=last_status,
                    last_error=last_error,
                    enabled=enabled,
                    cron=cron,
                    schedule_enabled=schedule_enabled,
                    table_samples_enabled=table_samples_enabled,
                    alert_count=alert_count,
                    schema_drift_count=schema_drift_count,
                    test_count=test_count,
                )
            )
        return out

    async def get_project(self, name: str) -> Optional[dict[str, Any]]:
        """Return the meta + freshness summary for a single project, or None.

        ``None`` (not a 404-shaped dict) so callers can ``if summary is None``.
        Alert / drift / test counts come from the DB columns (see
        ``list_projects``); only the single project's small summary
        artefacts are read for the freshness rollup + ``has_reports``
        gate. Hidden when the project is disabled or no longer
        ``DATA_QUALITY`` enrolled.
        """
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            snap = (
                row.name,
                row.path,
                row.last_run_at,
                row.last_status,
                row.last_error,
                row.enabled,
                row.cron,
                row.schedule_enabled,
                row.table_samples_enabled,
                row.alert_count or 0,
                row.schema_drift_count or 0,
                row.test_count or 0,
            )

        (
            name_,
            path,
            last_run_at,
            last_status,
            last_error,
            enabled,
            cron,
            schedule_enabled,
            table_samples_enabled,
            alert_count,
            schema_drift_count,
            test_count,
        ) = snap
        if not enabled or not is_data_quality_enrolled(path):
            return None
        reports = _load_reports(name_, files=SUMMARY_REPORT_FILES)
        summary = ProjectSummary(
            name=name_,
            path=path,
            last_run_at=last_run_at,
            last_status=last_status,
            last_error=last_error,
            enabled=enabled,
            cron=cron,
            schedule_enabled=schedule_enabled,
            table_samples_enabled=table_samples_enabled,
            alert_count=alert_count,
            schema_drift_count=schema_drift_count,
            test_count=test_count,
        )
        payload = summary.to_dict()
        payload["freshness"] = _freshness_summary_from_reports(reports)
        # Presence check uses the small files only — enough for the SPA
        # "has artefacts" gate without reading overview/manifest.
        payload["has_reports"] = any(
            reports.get(fname) is not None for fname in SUMMARY_REPORT_FILES
        )
        payload["reports_dir"] = str(reports_dir(name_))
        return payload

    async def table_samples_enabled(self, name: str) -> bool:
        """Admin switch for sample rows; unknown projects count as enabled."""
        async with SessionLocal() as session:
            value = (
                await session.execute(
                    select(QualityProject.table_samples_enabled).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
        return True if value is None else bool(value)

    async def update_settings(
        self,
        name: str,
        *,
        cron: Optional[str] = None,
        enabled: Optional[bool] = None,
        table_samples_enabled: Optional[bool] = None,
    ) -> Optional[QualityProject]:
        """PATCH a project's cron / schedule switch. Returns the updated row or None.

        ``enabled`` maps to the ``schedule_enabled`` column — the
        operator-facing SCHEDULE toggle — and deliberately does NOT
        touch ``enabled`` (the enrollment flag the filesystem sync
        owns). Cron expressions are validated by the router before this
        is called, so anything arriving here is already croniter-valid.
        """
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            if cron is not None:
                row.cron = cron
            if enabled is not None:
                row.schedule_enabled = enabled
            if table_samples_enabled is not None:
                row.table_samples_enabled = table_samples_enabled
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return row

    async def mark_running(self, name: str) -> Optional[QualityProject]:
        """Stamp ``last_status='running'`` on a project before a regen kicks off.

        Returns the row so the runner can record the run row without a
        second SELECT.
        """
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.last_status = "running"
            row.last_error = None
            row.last_run_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return row

    async def mark_finished(
        self,
        name: str,
        *,
        status: str,
        error: Optional[str] = None,
    ) -> Optional[QualityProject]:
        """Stamp ``last_status='success'/'error'`` after a regen finishes."""
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(QualityProject).where(QualityProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.last_status = status
            row.last_error = error
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return row


# Module-level singleton — see ``get_registry()``.
_registry: Optional[ProjectRegistry] = None


def get_registry() -> ProjectRegistry:
    global _registry
    if _registry is None:
        _registry = ProjectRegistry()
    return _registry