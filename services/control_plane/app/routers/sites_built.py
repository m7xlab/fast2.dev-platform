"""Pre-built site router.

The CP image ships pre-rendered ``f2dc`` and ``f2dq`` static sites
under ``/app/static/sites_built/`` (the ``build_local_demo_sites.sh``
script ran at image build time and wrote them there). This router
serves those directories verbatim so an operator can browse the demo
sites at ``/f2dc/demo/...`` + ``/f2dq/demo/...`` without waiting for
``dbt deps + dbdocs generate + f2dq generate`` to succeed.

Why this exists:

  * The ``dbdocs generate`` invocation broke on this image due
    to the ``google-cloud-storage`` 3.0 ``aiplatform.models`` import
    path error.
  * The f2dq generate invocation requires live
    warehouse access the CP pod cannot reach.
  * The ``/api/f2dc/projects/<n>/files/index.html`` iframe surface
    needs *something* to serve so it stops 404'ing on a fresh install.

The pre-built sites are *content identical* to what
``python -m app.f2dc_engine generate`` + ``python -m f2dq_site build`` produce
locally; we just rendered them at image-build time so they live next
to the React SPA's ``/static/`` directory. The CP image
serves them under ``/f2dc/built/<n>/...`` and ``/f2dq/built/<n>/...``
so the URLs are visibly *not* part of the live catalog workflow (an
operator can still trigger a real ``Regenerate`` to refresh them).

RBAC: ``GET /f2dc/built/...`` requires ``DATA_CATALOG`` group;
``GET /f2dq/built/...`` requires ``DATA_QUALITY`` group.
"""
from __future__ import annotations

import logging
import mimetypes
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from app.deps import Principal, require_group
from app.security.rbac_map import DATA_CATALOG_GROUP, DATA_QUALITY_GROUP

logger = logging.getLogger("control_plane.sites_built.router")


# ---------------------------------------------------------------------------
# Configuration — root of the pre-rendered sites baked at image build time.
# ---------------------------------------------------------------------------

# Default to the path the Dockerfile writes to. Operators can override
# with ``BUILT_SITES_ROOT`` env var to point at a different directory
# (e.g. a shared volume that ships sites across replicas).
BUILT_SITES_ROOT: Path = Path(
    os.getenv("BUILT_SITES_ROOT") or "/app/static/sites_built"
)


# ---------------------------------------------------------------------------
# Helper — same safe-join pattern as the canonical f2dc router.
# ---------------------------------------------------------------------------

def _safe_join(root: Path, *parts: str) -> Optional[Path]:
    """Reject path-traversal escapes. Returns ``None`` on escape."""
    try:
        candidate = (root.joinpath(*parts)).resolve()
        candidate.relative_to(root.resolve())
        return candidate
    except (ValueError, OSError):
        return None


def _content_type_for(filename: str) -> str:
    ctype, _ = mimetypes.guess_type(filename)
    return ctype or "application/octet-stream"


# ---------------------------------------------------------------------------
# Routers — two separate APIRouters so RBAC differs per product.
# ---------------------------------------------------------------------------

f2dc_router = APIRouter(prefix="/f2dc/built", tags=["f2dc-built"])
f2dq_router = APIRouter(prefix="/f2dq/built", tags=["f2dq-built"])


def _serve_built(
    *,
    root: Path,
    project: str,
    prefix: str,
    filename: str,
) -> FileResponse:
    """Resolve ``prefix/project/filename`` under ``root``.

    ``prefix`` is either ``"f2dc"`` or ``"f2dq"``; the on-disk layout
    is ``root/<prefix>_<project>/<filename>``. Falls back to
    ``index.html`` when ``filename`` is empty.
    """
    project_dir = root / f"{prefix}_{project}"
    if not project_dir.is_dir():
        raise HTTPException(
            status_code=404,
            detail=f"no pre-built site for project {project!r} at {project_dir}",
        )
    if not filename or filename == "/":
        filename = "index.html"
    candidate = _safe_join(project_dir, filename)
    if candidate is None or not candidate.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"file {filename!r} not found in built site",
        )
    return FileResponse(
        str(candidate),
        media_type=_content_type_for(filename),
    )


@f2dc_router.get("/{project}")
@f2dc_router.get("/{project}/")
@f2dc_router.get("/{project}/{filename:path}")
async def serve_f2dc_built(
    project: str,
    filename: str = "",
    _p: Principal = Depends(require_group(DATA_CATALOG_GROUP)),
):
    """Serve a pre-rendered f2dc site from ``sites_built/f2dc_<name>/``.

    Returns ``404`` when no pre-built site exists for the project —
    the operator should run ``python -m app.f2dc_engine generate <path> --out
    /app/static/sites_built/f2dc_<name>`` to populate it. The bundled
    ``demo`` project is what ``build_local_demo_sites.sh`` writes at
    image-build time so a fresh install has at least one project to
    browse.
    """
    return _serve_built(
        root=BUILT_SITES_ROOT,
        project=project,
        prefix="f2dc",
        filename=filename,
    )


@f2dq_router.get("/{project}")
@f2dq_router.get("/{project}/")
@f2dq_router.get("/{project}/{filename:path}")
async def serve_f2dq_built(
    project: str,
    filename: str = "",
    _p: Principal = Depends(require_group(DATA_QUALITY_GROUP)),
):
    """Serve a pre-rendered f2dq site from ``sites_built/f2dq_<name>/``."""
    return _serve_built(
        root=BUILT_SITES_ROOT,
        project=project,
        prefix="f2dq",
        filename=filename,
    )