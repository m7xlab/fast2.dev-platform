"""Admin → PR descriptions: edit how control-plane pull requests are described."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models.pr_templates import PrTemplate
from app.security.keycloak import Principal, require_admin
from app.services.dbt_mgmt import pr_body

logger = logging.getLogger("control_plane.pr_templates")

router = APIRouter(prefix="/api/admin/pr-templates", tags=["admin"])

Mode = Literal["smart", "stored"]

SAMPLES: dict[str, pr_body.PrContext] = {
    "config_change": pr_body.PrContext(
        kind="config_change",
        project="example_project",
        summary="Automated dbt project config change for `example_project`: `dbt_airflow_variables.yml`.",
        files=["example_project/dbt_airflow_variables.yml"],
        actor="jane.doe",
        branch="cfg/example_project_1a2b3c4d",
        title="config: update example_project project parameters",
    ),
    "rename": pr_body.PrContext(
        kind="rename",
        project="new_name",
        summary="Project rename `old_name` -> `new_name` from Data Project Management.",
        files=["old_name/", "new_name/"],
        actor="jane.doe",
        branch="cfg/rename_new_name_1700000000",
        title="rename: old_name -> new_name",
    ),
    "new_project": pr_body.PrContext(
        kind="new_project",
        project="example_project",
        summary="Scaffolding for the new dbt project `example_project`.",
        files=["example_project/dbt_project.yml", "example_project/profiles.yml"],
        actor="jane.doe",
        branch="feat/example_project-1700000000",
        title="feat: scaffold example_project",
    ),
}


class TemplateIn(BaseModel):
    mode: Mode = "smart"
    body_template: str = Field(..., min_length=1, max_length=20000)


class PreviewIn(BaseModel):
    kind: str
    mode: Mode = "smart"
    body_template: str | None = Field(default=None, max_length=20000)


def _check_kind(kind: str) -> pr_body.Kind:
    k = pr_body.KINDS.get(kind)
    if k is None:
        raise HTTPException(status_code=404, detail=f"unknown PR kind {kind!r}")
    return k


async def _repo_template() -> str | None:
    """The data-model repo's PR template from the read clone (best effort)."""
    try:
        from app.routers.dbt_manage import _manager

        manager = await asyncio.to_thread(_manager)
        repo = manager.repo
        if repo is None:
            return None
        try:
            await asyncio.to_thread(repo.remotes.origin.pull)
        except Exception:  # noqa: BLE001
            pass
        return pr_body.read_repo_template(repo.working_tree_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not read the repo PR template: %s", exc)
        return None


def _row_out(kind: pr_body.Kind, row: PrTemplate | None) -> dict[str, Any]:
    return {
        "kind": kind.key,
        "label": kind.label,
        "mode": row.mode if row else "smart",
        "body_template": row.body_template if row else pr_body.DEFAULT_TEMPLATE,
        "is_default": row is None,
        "updated_by": row.updated_by if row else None,
        "updated_at": row.updated_at.isoformat() if row and row.updated_at else None,
    }


@router.get("")
async def list_templates(
    db: AsyncSession = Depends(get_db),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    kinds = []
    for kind in pr_body.KINDS.values():
        kinds.append(_row_out(kind, await db.get(PrTemplate, kind.key)))
    repo_template = await _repo_template()
    return {
        "kinds": kinds,
        "placeholders": list(pr_body.PLACEHOLDERS),
        "default_template": pr_body.DEFAULT_TEMPLATE,
        "repo_template_found": repo_template is not None,
    }


@router.put("/{kind}")
async def save_template(
    kind: str,
    payload: TemplateIn,
    db: AsyncSession = Depends(get_db),
    admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    k = _check_kind(kind)
    row = await db.get(PrTemplate, kind)
    if row is None:
        row = PrTemplate(kind=kind)
        db.add(row)
    row.mode = payload.mode
    row.body_template = payload.body_template
    row.updated_at = datetime.now(timezone.utc)
    row.updated_by = admin.username
    await db.commit()
    logger.info("PR template %s saved by %s (mode=%s)", kind, admin.username, payload.mode)
    return _row_out(k, row)


@router.delete("/{kind}")
async def reset_template(
    kind: str,
    db: AsyncSession = Depends(get_db),
    admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    k = _check_kind(kind)
    row = await db.get(PrTemplate, kind)
    if row is not None:
        await db.delete(row)
        await db.commit()
        logger.info("PR template %s reset to default by %s", kind, admin.username)
    return _row_out(k, None)


@router.post("/preview")
async def preview(
    payload: PreviewIn,
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    _check_kind(payload.kind)
    repo_template = await _repo_template() if payload.mode == "smart" else None
    result = pr_body.compose(
        SAMPLES[payload.kind],
        mode=payload.mode,
        stored_template=payload.body_template,
        repo_template=repo_template,
    )
    return {"body": result.body, "strategy": result.strategy, "warning": result.warning}
