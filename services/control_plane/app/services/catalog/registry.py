"""F2DC (fast2.dev Data Catalog) project registry.

Walks ``/data/projects/`` on startup and keeps the ``f2dc_projects`` table
in sync with the filesystem. Each subdirectory of ``/data/projects`` that
contains a ``dbt_project.yml`` is treated as a registered dbt project, and
the row is created with sane defaults (``enabled=True``,
``cron="0 5 * * *"``, ``last_status="never"``).

If a row exists in the DB but the directory has disappeared, the row is
flagged ``enabled=False`` (we do NOT delete it — the cron job keeps
referring to it, and we want to surface "missing project" cleanly via the
``last_error`` audit trail). The operator can re-create the directory or
PATCH the project back to ``enabled=True`` once it's restored.

Reading the per-project dbt / dbdocs outputs (``target/manifest.json``,
``target/catalog.json``, ``target/site/``) is done lazily by the helpers
below — they never block startup, and they tolerate missing files (the
project may have never been regenerated). The dbt-docs site lives at
``<project>/target/site/`` (the upstream default for ``dbdocs generate``
with ``output_dir="target/site"``), so we look there directly.

Mirrors the structure of ``app/services/quality/registry.py`` so
operators moving between the two surfaces feel at home. The classes here
are called ``CatalogProject`` / ``CatalogBuild``.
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
from typing import Any, Optional

from sqlalchemy import select

from app.services.shared.paths import safe_join, safe_name
from app.db import SessionLocal
from app.f2dc_engine.artifacts import is_project_node, project_name_of
from app.models.catalog import CatalogProject

logger = logging.getLogger("control_plane.catalog.registry")


# ---------------------------------------------------------------------------
# Filesystem layout constants
# ---------------------------------------------------------------------------

# Root of the dbt-project workspace. The dbt-docs site output lives at
# ``<root>/<name>/target/site/`` per the upstream ``dbdocs generate``
# default (``output_dir="target/site"``). Env vars keep the legacy
# ``F2DQ_`` / ``F2QA_`` prefixes for back-compat with operators who
# already set them; new code SHOULD prefer ``F2DC_``.
PROJECTS_ROOT: Path = Path(
    os.getenv("F2DC_PROJECTS_ROOT")
    or os.getenv("F2DQ_PROJECTS_ROOT")
    or os.getenv("F2QA_PROJECTS_ROOT")
    or "/data/projects"
)

# Reports root — the SAME PVC tree f2dq writes its artefacts to
# (``/data/reports/<project>/``). f2dc writes its site + JSON artefacts into
# a distinct ``f2dc/`` subfolder so both products share the volume without
# stepping on each other. Env vars mirror the quality registry's convention.
REPORTS_ROOT: Path = Path(
    os.getenv("F2DC_REPORTS_ROOT")
    or os.getenv("F2DQ_REPORTS_ROOT")
    or os.getenv("F2QA_REPORTS_ROOT")
    or "/data/reports"
)


@dataclass
class ProjectSummary:
    """Lightweight view returned by ``list_projects()``.

    All counts default to 0 so the SPA can render the grid even when no
    dbdocs output has ever been generated for the project (the
    ``last_status`` will be ``"never"`` in that case).
    """

    name: str
    path: str
    last_build_at: Optional[datetime]
    last_status: str
    last_error: Optional[str]
    enabled: bool
    model_count: int = 0
    column_count: int = 0
    has_erd: bool = False
    erd_enabled: bool = True
    last_built_size_bytes: int = 0
    # Trigger of the newest build ("ci" / "manual" / …) and the timestamp
    # of the newest build that came from the CI sync — f2dc has no schedule
    # (the catalog refreshes on every CI sync + manual "Run now"), so the
    # UI surfaces "last run (trigger)" and "last CI update" instead.
    last_build_trigger: Optional[str] = None
    last_ci_build_at: Optional[datetime] = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "path": self.path,
            "last_build_at": self.last_build_at.isoformat() if self.last_build_at else None,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "enabled": self.enabled,
            "model_count": self.model_count,
            "column_count": self.column_count,
            "has_erd": self.has_erd,
            "erd_enabled": self.erd_enabled,
            "last_built_size_bytes": self.last_built_size_bytes,
            "last_build_trigger": self.last_build_trigger,
            "last_ci_build_at": (
                self.last_ci_build_at.isoformat() if self.last_ci_build_at else None
            ),
        }
        d.update(self.extra)
        return d


# ---------------------------------------------------------------------------
# Helpers (filesystem reads — never touch the DB)
# ---------------------------------------------------------------------------

def site_dir(project: str) -> Path:
    """Return ``<projects_root>/<project>/target/site/`` (legacy build output)."""
    return PROJECTS_ROOT / project / "target" / "site"


def report_site_dir(project: str) -> Path:
    """Return ``<reports_root>/<project>/f2dc/`` — the canonical f2dc site dir.

    This is where the regeneration runner writes the built catalog site + JSON
    artefacts (shared PVC with f2dq; no new volumes). ``target/site/`` is kept
    as a legacy fallback for operators with pre-fork builds.
    """
    return safe_join(REPORTS_ROOT, safe_name(project), "f2dc")


def site_dirs(project: str) -> list[Path]:
    """Every directory that may hold an f2dc site, in serving priority order."""
    return [report_site_dir(project), site_dir(project)]


def existing_site_dir(project: str) -> Optional[Path]:
    """The first site directory that exists on disk, or ``None``."""
    for candidate in site_dirs(project):
        if candidate.is_dir():
            return candidate
    return None


def manifest_path(project: str) -> Path:
    return PROJECTS_ROOT / project / "target" / "manifest.json"


def request_manifest_path(project: str) -> Path:
    return safe_join(PROJECTS_ROOT, safe_name(project), "target", "manifest.json")


def catalog_path(project: str) -> Path:
    return PROJECTS_ROOT / project / "target" / "catalog.json"


def _safe_read_json(path: Path) -> Optional[dict[str, Any]]:
    """Read JSON from ``path``; return None on missing/corrupt files."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("could not parse %s: %s", path, exc)
        return None


def _project_nodes(manifest_doc: dict[str, Any]) -> dict[str, Any]:
    """The manifest's ``nodes`` entries owned by the root project.

    Installed dbt-package content (``f2dq``, ``dbt_utils``, …) is NOT part of
    the project's catalog and never counts — mirrors the engine's one filter
    (``f2dc_engine.artifacts.scope_to_project``). Fails open on manifests
    without a project name.
    """
    nodes = manifest_doc.get("nodes") or {}
    if not isinstance(nodes, dict):
        return {}
    project_name = project_name_of(manifest_doc)
    if not project_name:
        return nodes
    return {
        uid: node
        for uid, node in nodes.items()
        if isinstance(uid, str) and is_project_node(node, project_name)
    }


def _count_models(manifest_doc: Optional[dict[str, Any]]) -> int:
    """Count ``model.*`` unique_ids in the manifest.

    dbt ``manifest.json`` has a top-level ``nodes`` dict keyed by
    unique_id; we count entries whose key starts with ``"model."``.
    Other resource types (seed, snapshot, test) are intentionally not
    counted — the SPA grid advertises "model browser" so we want the
    headline number.
    """
    if not isinstance(manifest_doc, dict):
        return 0
    nodes = _project_nodes(manifest_doc)
    return sum(1 for uid in nodes if isinstance(uid, str) and uid.startswith("model."))


def _count_columns(manifest_doc: Optional[dict[str, Any]]) -> int:
    """Sum the ``columns`` dict size across every model node.

    A model's ``columns`` is ``Dict[str, {name, description, data_type, ...}]``
    in the manifest; we sum the key count. Models with no columns declared
    contribute 0.
    """
    if not isinstance(manifest_doc, dict):
        return 0
    nodes = _project_nodes(manifest_doc)
    if not isinstance(nodes, dict):
        return 0
    total = 0
    for uid, node in nodes.items():
        if not isinstance(uid, str) or not uid.startswith("model."):
            continue
        if not isinstance(node, dict):
            continue
        cols = node.get("columns") or {}
        if isinstance(cols, dict):
            total += len(cols)
        elif isinstance(cols, list):
            total += len(cols)
    return total


def _has_erd(site: Path) -> bool:
    """Return True if the site advertises a non-empty ERD payload.

    The f2dc builder writes a top-level ``erd.json`` (``{nodes, edges, algo}``)
    for every project; the meaningful check is whether any relationship edge
    was actually detected. Older builds (and the legacy generator) may leave
    per-model payloads under ``api/v1/erd/`` or a plain ``erd.json`` blob —
    those are treated as "has ERD" as before.
    """
    if not site.is_dir():
        return False
    erd_dir = site / "api" / "v1" / "erd"
    if erd_dir.is_dir() and any(erd_dir.iterdir()):
        return True
    erd_json = site / "erd.json"
    if erd_json.is_file():
        doc = _safe_read_json(erd_json)
        if isinstance(doc, dict) and "edges" in doc:
            return bool(doc.get("edges"))
        return True
    return False


def _dir_size_bytes(root: Path) -> int:
    """Total size of every file under ``root``, recursively (symlinks not followed).

    A missing root returns 0. We don't catch ``OSError`` per file because a
    half-built ``target/site/`` (dbdocs regenerate in flight) can legitimately
    have transient unreadable entries — we let the caller surface the OSError.
    """
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError as exc:
            logger.debug("skipping %s during size walk: %s", path, exc)
            continue
    return total


def _build_trigger_summary(
    row: CatalogProject,
) -> tuple[Optional[str], Optional[datetime]]:
    """(trigger of the newest build, started_at of the newest CI build).

    The ``builds`` relationship is ``lazy="selectin"`` so the rows are
    already loaded — no extra query here. CI syncs run with
    ``trigger="ci"`` (``app/services/ci_sync.py``).
    """
    builds = list(row.builds or [])
    if not builds:
        return None, None
    latest = max(builds, key=lambda b: b.started_at)
    last_ci = max(
        (b for b in builds if b.trigger == "ci"),
        key=lambda b: b.started_at,
        default=None,
    )
    return latest.trigger, (last_ci.started_at if last_ci else None)


def _build_summary(row: CatalogProject) -> ProjectSummary:
    """Build a ``ProjectSummary`` from the DB row ONLY.

    The metric columns (``model_count``, ``column_count``, ``has_erd``,
    ``last_built_size_bytes``) are persisted by the regen runner at build
    time (``app.services.catalog.runner``) and by the post-boot
    background metrics refresh (``CatalogRegistry.refresh_all_metrics``).
    The list/detail request path NEVER parses ``manifest.json`` or walks
    the site tree — with hundreds of projects that work (tens of MB per
    manifest) must stay off both the request path and ``lifespan()``.
    Metrics are briefly stale (or zero on a fresh install) until the
    background refresh finishes — by design.
    """
    last_build_trigger, last_ci_build_at = _build_trigger_summary(row)

    return ProjectSummary(
        name=row.name,
        path=row.path,
        last_build_at=row.last_build_at,
        last_status=row.last_status,
        last_error=row.last_error,
        enabled=row.enabled,
        model_count=row.model_count or 0,
        column_count=row.column_count or 0,
        has_erd=bool(row.has_erd),
        erd_enabled=row.erd_enabled is not False,
        last_built_size_bytes=row.last_built_size_bytes or 0,
        last_build_trigger=last_build_trigger,
        last_ci_build_at=last_ci_build_at,
    )


def compute_metrics(
    name: str,
    *,
    fallback_size_bytes: int = 0,
) -> tuple[int, int, bool, int]:
    """Expensive per-project FS reads: parse ``target/manifest.json`` (can be
    tens of MB), detect the ERD payload, and size the site directory.

    ALWAYS call this via ``asyncio.to_thread`` (post-boot background
    metrics refresh) or from the regen runner's worker thread — never
    from ``lifespan()`` or a request handler. Returns
    ``(model_count, column_count, has_erd, size_bytes)``.
    """
    site = existing_site_dir(name) or site_dir(name)
    manifest = _safe_read_json(manifest_path(name))

    model_count = _count_models(manifest)
    column_count = _count_columns(manifest)
    has_erd = _has_erd(site)
    try:
        size_bytes = _dir_size_bytes(site)
    except OSError as exc:
        logger.warning("could not size %s: %s", site, exc)
        size_bytes = fallback_size_bytes  # keep the last good value
    return model_count, column_count, has_erd, size_bytes


# ---------------------------------------------------------------------------
# Registry class (talks to the DB)
# ---------------------------------------------------------------------------

class CatalogRegistry:
    """Filesystem ↔ DB sync for F2DC catalog projects.

    Use as a module-level singleton: ``registry = CatalogRegistry()`` then
    ``await registry.sync_with_filesystem()`` from the app lifespan. The
    class holds no per-request state — every method opens its own session.
    """

    def __init__(self, *, projects_root: Path = PROJECTS_ROOT) -> None:
        self.projects_root = projects_root

    # ----- Filesystem walks --------------------------------------------------

    def scan_filesystem(self) -> list[tuple[str, Path]]:
        """Return ``[(project_name, project_path), ...]`` for every dbt project
        present on the filesystem under ``projects_root``.

        A subdirectory is treated as a project iff it contains a
        ``dbt_project.yml``. We do NOT verify ``packages.yml`` here —
        that's a sync-time invariant, not a registration gate.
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
            out.append((entry.name, entry))
        return out

    def ensure_root_directories(self) -> None:
        """Create ``projects_root`` if missing.

        Called at lifespan startup BEFORE ``sync_with_filesystem`` so an
        empty PVC just yields zero registered projects instead of crashing
        the pod. A loud warning is logged either way because the platform
        operator probably wanted a PV mounted at ``/data``.
        """
        try:
            self.projects_root.mkdir(parents=True, exist_ok=True)
            logger.info(
                "f2dc projects root %s is writable", self.projects_root
            )
        except OSError as exc:
            logger.warning(
                "f2dc projects root %s is NOT writable: %s — "
                "check that the PersistentVolume is mounted correctly",
                self.projects_root, exc,
            )

    # ----- DB sync -----------------------------------------------------------

    async def sync_with_filesystem(self) -> dict[str, int]:
        """Reconcile DB rows with the filesystem.

        Returns a small diff report for the lifespan log:
            ``{"added": 3, "missing": 1, "enabled": 7}``
        """
        fs_projects = self.scan_filesystem()
        fs_names = {name for name, _ in fs_projects}

        diff = {"added": 0, "missing": 0, "enabled": 0, "disabled": 0}
        async with SessionLocal() as session:
            rows = (
                await session.execute(select(CatalogProject))
            ).scalars().all()
            db_by_name = {row.name: row for row in rows}

            # 1. INSERT new ones
            for name, path in fs_projects:
                if name in db_by_name:
                    row = db_by_name[name]
                    # If the row had been auto-disabled because the dir
                    # disappeared, re-enable it now that the dir is back.
                    if not row.enabled:
                        row.enabled = True
                        row.last_error = None
                        diff["enabled"] += 1
                    # Always re-sync the absolute path in case the mount
                    # moved (PVC rebind).
                    row.path = str(path)
                    continue
                session.add(
                    CatalogProject(
                        name=name,
                        path=str(path),
                        last_status="never",
                        cron="0 5 * * *",
                        enabled=True,
                    )
                )
                diff["added"] += 1

            # 2. Disable rows whose dirs vanished. We don't DELETE so the
            # cron history + audit trail survive a transient PV unmount.
            for name, row in db_by_name.items():
                if name not in fs_names and row.enabled:
                    row.enabled = False
                    row.last_error = (
                        f"project directory {row.path} not found on filesystem"
                    )
                    diff["missing"] += 1
                elif name not in fs_names:
                    diff["disabled"] += 1

            await session.commit()
        logger.info("f2dc registry sync: %s", diff)
        return diff

    async def refresh_all_metrics(self) -> dict[str, int]:
        """Recompute + persist every project's metric columns from the FS.

        The heavy work (``manifest.json`` parse + site dir size walk) runs
        on a worker thread via ``asyncio.to_thread`` per project so the
        event loop keeps serving. Called by the post-boot background
        metrics refresh (``app.main.background_metrics_refresh``) —
        ``sync_with_filesystem`` deliberately never does this work because
        it must stay cheap enough to block startup for milliseconds even    with 500+ projects.

        Returns ``{"refreshed": N, "failed": M}``; a single project
        failure is logged and skipped (the next boot refresh retries it).
        """
        async with SessionLocal() as session:
            rows = (
                await session.execute(select(CatalogProject))
            ).scalars().all()
            jobs = [(row.name, row.last_built_size_bytes or 0) for row in rows]

        done = failed = 0
        for name, fallback_size in jobs:
            try:
                model_count, column_count, has_erd, size_bytes = (
                    await asyncio.to_thread(
                        compute_metrics,
                        name,
                        fallback_size_bytes=fallback_size,
                    )
                )
                await self.update_metrics(
                    name,
                    model_count=model_count,
                    column_count=column_count,
                    has_erd=has_erd,
                    size_bytes=size_bytes,
                )
                done += 1
            except Exception:  # noqa: BLE001
                failed += 1
                logger.exception("f2dc metrics refresh failed for %s", name)
        logger.info("f2dc metrics refresh: %d refreshed, %d failed", done, failed)
        return {"refreshed": done, "failed": failed}

    # ----- Read helpers ------------------------------------------------------

    async def list_projects(self) -> list[ProjectSummary]:
        """Return a ``ProjectSummary`` for every row in the DB.

        Order: by ``name`` ascending so the SPA grid is deterministic.
        """
        out: list[ProjectSummary] = []
        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(CatalogProject).order_by(CatalogProject.name)
                )
            ).scalars().all()
            for row in rows:
                out.append(_build_summary(row))
        return out

    async def get_project(self, name: str) -> Optional[dict[str, Any]]:
        """Return the meta + summary for a single project, or None.

        ``None`` (not a 404-shaped dict) so callers can ``if summary is None``.
        """
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(CatalogProject).where(CatalogProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            summary = _build_summary(row)
            payload = summary.to_dict()
            payload["has_site"] = existing_site_dir(name) is not None
            payload["site_dir"] = str(existing_site_dir(name) or report_site_dir(name))
            payload["manifest_path"] = str(manifest_path(name))
            payload["catalog_path"] = str(catalog_path(name))
            return payload

    async def mark_running(self, name: str) -> Optional[CatalogProject]:
        """Stamp ``last_status='running'`` on a project before a regen kicks off.

        Returns the row so the runner can record the build row without a
        second SELECT.
        """
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(CatalogProject).where(CatalogProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.last_status = "running"
            row.last_error = None
            row.last_build_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return row

    async def mark_finished(
        self,
        name: str,
        *,
        status: str,
        error: Optional[str] = None,
    ) -> Optional[CatalogProject]:
        """Stamp ``last_status='success'/'error'`` after a regen finishes."""
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(CatalogProject).where(CatalogProject.name == name)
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

    async def update_metrics(
        self,
        name: str,
        *,
        model_count: int,
        column_count: int,
        has_erd: bool,
        size_bytes: int,
    ) -> Optional[CatalogProject]:
        """Refresh the summary metric columns after a successful build."""
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(CatalogProject).where(CatalogProject.name == name)
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.model_count = model_count
            row.column_count = column_count
            row.has_erd = has_erd
            row.last_built_size_bytes = size_bytes
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return row

    def _cleanup_reports(self, name: str) -> bool:
        """Best-effort delete of ``REPORTS_ROOT/<name>/f2dc/``. Never touches
        the dbt project tree (mirrors the f2dq registry's ``_cleanup_reports``;
        scoped to the ``f2dc/`` subfolder so f2dq artefacts survive)."""
        try:
            target = report_site_dir(name)
        except ValueError:
            return False
        if not target.exists():
            return False
        try:
            shutil.rmtree(target)
            logger.info("removed f2dc reports dir %s", target)
            return True
        except OSError as exc:
            logger.warning("could not remove reports dir %s: %s", target, exc)
            return False

    def _cleanup_project_dir(self, name: str) -> bool:
        """Best-effort delete of ``PROJECTS_ROOT/<name>/`` (the dbt tree).

        Without this the filesystem sync re-registers the project on the
        next boot / CI sync, so "Remove" would never stick. Safety: the
        resolved target must be a DIRECT child of the resolved projects
        root — names like ``../evil`` (or a symlinked entry pointing out
        of the workspace) are refused, never followed.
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
        """Remove a Catalog project from the registry (explicit unenroll).

        * Hard-deletes the ``f2dc_projects`` row (``f2dc_builds`` cascade).
        * Removes ``PROJECTS_ROOT/<name>`` so the filesystem sync cannot
          re-register the project on the next boot / CI sync.
        * Optionally removes ``REPORTS_ROOT/<name>/f2dc/`` generated reports.

        Returns a small result dict, or ``None`` if the name was unknown.
        Mirrors ``app/services/quality/registry.py::unenroll`` (f2dq).
        """
        async with SessionLocal() as session:
            row = (
                await session.execute(
                    select(CatalogProject).where(CatalogProject.name == name)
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
                "from the repository."
            ),
        }


# Module-level singleton — see ``get_registry()``.
_registry: Optional[CatalogRegistry] = None


def get_registry() -> CatalogRegistry:
    global _registry
    if _registry is None:
        _registry = CatalogRegistry()
    return _registry