"""Machine-auth CI callbacks (Argo WorkflowTemplates → control plane)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.security.keycloak import require_ci_client
from app.services import ci_sync

logger = logging.getLogger("control_plane.ci")

router = APIRouter(prefix="/api/ci", tags=["ci"])


class SyncBody(BaseModel):
    revision: str = Field(..., min_length=1, max_length=128)
    branch: str = Field(default="main", max_length=256)


@router.post("/projects/{name}/sync", status_code=202)
async def sync_project(
    name: str,
    body: SyncBody,
    _claims: dict = Depends(require_ci_client),
) -> dict[str, Any]:
    """Pull the project at ``revision`` into /data/projects and rebuild catalog + quality."""
    if not ci_sync.valid_project_name(name):
        raise HTTPException(status_code=400, detail="invalid project name")
    try:
        result = await asyncio.to_thread(ci_sync.materialize_project, name, body.revision)
        payload = await ci_sync.after_materialize(name, body.revision, body.branch, result)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("ci sync failed for %s@%s", name, body.revision)
        raise HTTPException(status_code=500, detail=f"ci sync failed: {exc}") from exc
    return payload
