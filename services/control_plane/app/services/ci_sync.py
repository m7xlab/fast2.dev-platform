"""Pull a dbt project from git at a revision into ``/data/projects`` for f2dc/f2dq."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tempfile
from pathlib import Path

from app.services.catalog.registry import PROJECTS_ROOT, get_registry as get_catalog_registry
from app.services.catalog.runner import get_runner as get_catalog_runner
from app.services.quality.eligibility import is_data_quality_enrolled
from app.services.quality.registry import get_registry as get_quality_registry
from app.services.quality.runner import get_runner as get_quality_runner

logger = logging.getLogger("control_plane.ci_sync")

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_IGNORE = shutil.ignore_patterns(".git", "target", "logs", "dbt_packages", ".f2d")


def valid_project_name(name: str) -> bool:
    return bool(_NAME.fullmatch(name))


def materialize_project(name: str, revision: str) -> Path:
    """Clone the data-model repo at ``revision`` and copy ``name/`` into PROJECTS_ROOT."""
    from git import Repo
    from app.config import settings
    from app.services.dbt_init.git import build_authed_url

    PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="f2d-ci-sync-") as tmp:
        clone = Path(tmp) / "src"
        url = build_authed_url(str(settings.data_model_repo_url))
        repo = Repo.clone_from(url, str(clone), no_checkout=True)
        repo.git.fetch("origin", revision)
        repo.git.checkout("--force", revision)
        source = clone / name
        if not (source / "dbt_project.yml").is_file():
            raise FileNotFoundError(f"no dbt project {name!r} at revision {revision}")
        dest = PROJECTS_ROOT / name
        from app.dbt_engine.compile import _lock_for

        with _lock_for(name):
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(source, dest, ignore=_IGNORE)
        logger.info("materialized %s at %s from %s", name, dest, revision)
        return dest


async def after_materialize(name: str, revision: str, branch: str, dest: Path) -> dict:
    """Register the checked-out project and kick off catalog + quality rebuilds.

    Hybrid contract (console-sync P1/P3):
    * ``dbt deps`` + ``dbt parse`` must succeed or the sync returns 5xx.
    * DATA_QUALITY projects must have a detectable f2dq namespace
      after deps (fail hard — silent rot is worse than a red CI step).
    * f2dc/f2dq regenerate stays async; 202 means materialize + compile +
      namespace OK, not that regen finished.
    """
    catalog_diff = await get_catalog_registry().sync_with_filesystem()
    quality_diff = await get_quality_registry().sync_with_filesystem()

    # Import the *function* directly (not ``from app.dbt_engine import
    # compile`` then ``.compile``) — the package re-exports the function
    # and the attribute form raises AttributeError.
    from app.dbt_engine.compile import compile as _dbt_compile_fn

    # Materialize strips ``dbt_packages/``; always run deps here so the
    # git packages.yml (f2dq) is what lands under /data/projects.
    compile_result = await asyncio.to_thread(
        _dbt_compile_fn, name, project_root=dest
    )
    if not compile_result.ok:
        raise RuntimeError(
            f"dbt compile failed for {name}: {compile_result.error or 'unknown'}"
        )

    namespace: str | None = None
    if is_data_quality_enrolled(dest):
        from app.f2dq_engine.utils import detect_namespace

        try:
            namespace = await asyncio.to_thread(detect_namespace, dest)
        except (FileNotFoundError, RuntimeError) as exc:
            raise RuntimeError(
                f"f2dq namespace dispatch failed for {name}: {exc}"
            ) from exc
        logger.info(
            "ci sync %s: compile ok, quality namespace=%s", name, namespace
        )
    else:
        logger.info("ci sync %s: compile ok (DATA_QUALITY not enrolled)", name)

    # Fire-and-forget regen — SPA / regen-status surface failures.
    get_catalog_runner().regenerate(name, trigger="ci")
    if namespace is not None:
        get_quality_runner().regenerate(name, trigger="ci")
    return {
        "name": name,
        "revision": revision,
        "branch": branch,
        "path": str(dest),
        "catalog": catalog_diff,
        "quality": quality_diff,
        "state": "accepted",
        "compile_ok": True,
        "namespace": namespace,
        "regen": "async",
    }


async def sync_project(name: str, revision: str, branch: str = "main") -> dict:
    dest = materialize_project(name, revision)
    return await after_materialize(name, revision, branch, dest)
