"""dbt-init router (Stage 5 + Phase 0/1).

Originally ported from the removed legacy dbt-init API,
plus platform-defaults and Airbyte connections scrape endpoints.
"""
from __future__ import annotations

import logging
from typing import Any, Union

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.deps import Principal, require_can_edit, require_group
from app.routers.admin import _get_snap, require_dbt_operator_enabled
from app.schemas.dbt_init import (
    ApiOperatorInput,
    BashOperatorInput,
    GkeOperatorInput,
    InitOutput,
    K8sOperatorInput,
    PlatformDefaults,
)
from app.security.rbac_map import DATA_PROJECT_INIT_GROUP
from app.services.dbt_init import airbyte as airbyte_svc
from app.services.dbt_init.project import create_dbt_project

logger = logging.getLogger("control_plane.dbt_init")
router = APIRouter(prefix="/api/dbt/init", tags=["dbt-init"])


def _uses_gcp_project() -> bool:
    """A GCP project matters for a BigQuery warehouse or GCP-hosted workloads, whatever the other side is."""
    return settings.platform_dwh == "bigquery" or settings.cloud_provider == "gcp"


def _default_sa_email() -> str | None:
    if settings.platform_dwh != "bigquery":
        return None
    if settings.bq_sa_impersonate_email:
        return settings.bq_sa_impersonate_email
    if settings.bq_project_id:
        return f"dbt-sa@{settings.bq_project_id}.iam.gserviceaccount.com"
    return None


@router.get("/platform-defaults", response_model=PlatformDefaults)
async def platform_defaults(
    _principal: Principal = Depends(require_group(DATA_PROJECT_INIT_GROUP)),
    _editor: Principal = Depends(require_can_edit),
    db: AsyncSession = Depends(get_db),
) -> PlatformDefaults:
    """Platform-first defaults for the /dbt/new wizard."""
    snap = await _get_snap(db)
    if not snap["flags"].get("enable_dbt_init", True):
        raise HTTPException(status_code=403, detail="enable_dbt_init is disabled")
    ops = snap["operators"]
    return PlatformDefaults(
        platform_dwh=settings.platform_dwh,
        cloud_provider=settings.cloud_provider,
        gcp_project_id=settings.bq_project_id if _uses_gcp_project() else None,
        gcp_project_region=settings.bq_region if _uses_gcp_project() else None,
        gcp_project_sa_email=_default_sa_email(),
        warehouse_database=settings.motherduck_database or None if settings.platform_dwh == "motherduck" else None,
        workload_platforms=["Airflow", "Composer"] if settings.cloud_provider == "gcp" else ["Airflow"],
        data_model_repo_url=str(settings.data_model_repo_url),
        default_operator="bash" if bool(ops.get("bash", settings.feature_bash_operator)) else "k8s",
        default_namespace="data-orchestration",
        operators={
            "k8s": bool(ops.get("k8s", True)),
            "gke": bool(ops.get("gke", settings.feature_gke_operator)),
            "api": bool(ops.get("api", settings.feature_api_operator)),
            "bash": bool(ops.get("bash", settings.feature_bash_operator)),
        },
    )


@router.get("/airbyte/connections")
async def airbyte_connections(
    _principal: Principal = Depends(require_group(DATA_PROJECT_INIT_GROUP)),
) -> dict[str, Any]:
    """Public-API scrape for the Airbyte multi-select (old Flask shape)."""
    if not settings.airbyte_internal_api_url:
        raise HTTPException(
            status_code=503,
            detail="AIRBYTE_INTERNAL_API_URL is not configured",
        )
    connections = await airbyte_svc.list_connections_for_picker()
    workspace_id = await airbyte_svc.get_workspace_id()
    return {
        "workspace_id": workspace_id,
        "connections": connections,
    }


async def _create_project(
    payload: Union[K8sOperatorInput, ApiOperatorInput, BashOperatorInput, GkeOperatorInput],
    db: AsyncSession,
) -> InitOutput:
    operator = await require_dbt_operator_enabled(db, payload.operator)

    # Soft uniqueness vs repo listing (non-blocking warning path).
    try:
        from app.services.dbt_mgmt.project_manager import ProjectManager

        existing = await ProjectManager().list_projects()
        names = {
            (p.get("project_name") or p.get("name") or "")
            for p in (existing or [])
            if isinstance(p, dict)
        }
        if payload.dbt_project_name in names and not payload.reinit_project:
            raise HTTPException(
                status_code=409,
                detail=f"Project {payload.dbt_project_name!r} already exists in the data-model repo",
            )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("soft uniqueness check skipped: %s", exc)

    data = payload.model_dump(mode="json")
    # Always v2.
    data["init_version"] = "2"
    if not data.get("data_warehouse_platform"):
        data["data_warehouse_platform"] = settings.platform_dwh

    result = await create_dbt_project(operator, data)
    if not result.get("success"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=result.get("error_message") or "dbt project init failed",
        )

    return InitOutput(
        success=True,
        output=result.get("output") or {},
        dbt_project_name=result["dbt_project_name"],
        branch_name=result["branch_name"],
        branch_url=result.get("branch_url"),
    )


@router.post("/k8s", response_model=InitOutput, status_code=status.HTTP_201_CREATED)
async def init_k8s(
    payload: K8sOperatorInput,
    _principal: Principal = Depends(require_group(DATA_PROJECT_INIT_GROUP)),
    _editor: Principal = Depends(require_can_edit),
    db: AsyncSession = Depends(get_db),
) -> InitOutput:
    return await _create_project(payload, db)


@router.post("/gke", response_model=InitOutput, status_code=status.HTTP_201_CREATED)
async def init_gke(
    payload: GkeOperatorInput,
    _principal: Principal = Depends(require_group(DATA_PROJECT_INIT_GROUP)),
    _editor: Principal = Depends(require_can_edit),
    db: AsyncSession = Depends(get_db),
) -> InitOutput:
    return await _create_project(payload, db)


@router.post("/api", response_model=InitOutput, status_code=status.HTTP_201_CREATED)
async def init_api(
    payload: ApiOperatorInput,
    _principal: Principal = Depends(require_group(DATA_PROJECT_INIT_GROUP)),
    _editor: Principal = Depends(require_can_edit),
    db: AsyncSession = Depends(get_db),
) -> InitOutput:
    return await _create_project(payload, db)


@router.post("/bash", response_model=InitOutput, status_code=status.HTTP_201_CREATED)
async def init_bash(
    payload: BashOperatorInput,
    _principal: Principal = Depends(require_group(DATA_PROJECT_INIT_GROUP)),
    _editor: Principal = Depends(require_can_edit),
    db: AsyncSession = Depends(get_db),
) -> InitOutput:
    return await _create_project(payload, db)
