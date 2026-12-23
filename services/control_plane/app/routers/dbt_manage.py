"""dbt-mgmt router — Data Project Management (`/api/dbt/manage`).

Originally ported from the ``/api/v3/projects*`` endpoints of the removed
legacy dbt-mgmt API, delegating to ``ProjectManager``
(``app/services/dbt_mgmt/project_manager.py``).

Phase 1 (dbt Project Management rebuild) adds the config-editing API:

* ``GET  /projects``                       — enriched project cards
* ``GET  /projects/{name}/summary``        — info block + DAGs + file inventory
* ``GET  /projects/{name}/files/{file_id}``— raw + parsed (secrets MASKED)
* ``PUT  /projects/{name}/files/{file_id}``— stage a draft edit ({patches}|{raw})
* ``GET  /projects/{name}/drafts``         — staged edits + unified diffs
* ``DELETE /projects/{name}/drafts/{file_id}``
* ``POST /projects/{name}/validate``       — yamllint findings (CI row shape)
* ``POST /projects/{name}/publish``        — one commit on cfg/* branch + PR
* ``POST /projects/{name}/rename``         — copy + 3-part rename (branch + PR)
* ``GET  /projects/{name}/changes``        — recent audit-log rows

RBAC (product decision): reads require the ``Data_Project_Management``
group (any role); every mutation additionally requires the
Administrators or Users app role (``require_can_edit`` — Viewers are
read-only). Credential values are masked on read and rejected on write.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.services.shared.paths import safe_name
from app.deps import Principal, require_can_edit, require_group
from app.models.audit import AuditLog
from app.routers.admin import normalize_operator_key, require_dbt_operator_enabled
from app.security.rbac_map import DATA_PROJECT_MGMT_GROUP
from app.services.dbt_mgmt.project_manager import DraftConflict, ProjectManager

router = APIRouter(prefix="/api/dbt/manage", tags=["dbt-mgmt"])


@lru_cache(maxsize=1)
def _manager() -> ProjectManager:
    return ProjectManager()


_READ = [Depends(require_group(DATA_PROJECT_MGMT_GROUP))]
_WRITE = [Depends(require_group(DATA_PROJECT_MGMT_GROUP)), Depends(require_can_edit)]


class VariablesPayload(BaseModel):
    variables: dict[str, Any]


class ProfilesPayload(BaseModel):
    profiles: dict[str, Any]


class RenamePayload(BaseModel):
    new_name: str
    # Phase 1 product decision: copy + 3-part rename; default is move
    # semantics (the original directory is removed by the same change).
    keep_original: bool = False
    create_pr: bool = True


class OwnerPayload(BaseModel):
    owner: str


class CreateProjectPayload(BaseModel):
    """Payload for ``POST /api/dbt/manage/projects`` (scaffold)."""

    name: str
    level: str = "DEV"
    owner_email: str = ""
    features: dict[str, Any] | None = None


class UpdateProjectPayload(BaseModel):
    """Partial update; ``fields`` keys: ``owner``, ``variables``, ``profiles``."""

    fields: dict[str, Any]


class SecretOpPayload(BaseModel):
    """Tri-state credential op (Phase 2): keep / replace / clear.

    ``value`` is write-only for ``replace`` — it is masked out of every
    diff / audit artefact and never echoed back to the UI.
    """

    path: list[Any]
    action: str  # "keep" | "replace" | "clear"
    value: Any = None


class StageEditPayload(BaseModel):
    """Staged draft edit: ``patches`` and/or ``secrets`` or one ``raw``."""

    patches: list[dict[str, Any]] | None = None
    raw: str | None = None
    base_sha: str | None = None
    secrets: list[SecretOpPayload] | None = None


class PublishPayload(BaseModel):
    branch: str | None = None
    message: str | None = None
    create_pr: bool = True


class ValidatePayload(BaseModel):
    file_id: str


class RunDagPayload(BaseModel):
    conf: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# legacy-shaped surface (kept / repaired)
# ---------------------------------------------------------------------------


@router.get("/projects")
async def list_projects(_principal: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    """Enriched project list (owner, dates, level, features, manifest counts)."""
    return await _manager().list_projects()


@router.post(
    "/projects",
    status_code=status.HTTP_201_CREATED,
    summary="Scaffold a new dbt project",
)
async def create_project(
    payload: CreateProjectPayload,
    _p: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
) -> dict[str, Any]:
    try:
        return await _manager().create_project(
            name=payload.name,
            level=payload.level,
            owner_email=payload.owner_email,
            features=payload.features,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.patch(
    "/projects/{name}",
    summary="Partial update of an existing project",
)
async def update_project(
    name: str,
    payload: UpdateProjectPayload,
    _p: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
) -> dict[str, Any]:
    try:
        return await _manager().update_project(name, payload.fields)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/projects/{name}/info")
async def get_info(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    try:
        return await _manager().get_info(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")


@router.get("/projects/{name}/variables")
async def get_variables(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return await _manager().get_variables(name)


@router.get("/projects/{name}/profiles")
async def get_profiles(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    """profiles.yml with credential values masked (never leaves the API)."""
    return await _manager().get_profiles(name)


@router.get("/projects/{name}/owner")
async def get_owner(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    owner = _manager().get_owner(name)
    if owner is None:
        raise HTTPException(status_code=404, detail="no owner recorded")
    return {"owner": owner}


@router.get("/projects/{name}/airbyte")
async def get_airbyte(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"airbyte_connection_id": await _manager().get_airbyte_id(name)}


@router.get("/projects/{name}/airflow")
async def get_airflow(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"airflow_dag_id": await _manager().get_airflow_dag(name)}


@router.get("/projects/{name}/dates")
async def get_dates(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    m = _manager()
    created, modified = m.get_project_dates(name)
    return {"created_at": created, "last_modified": modified}


@router.get("/projects/{name}/status")
async def get_status(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return await _manager().get_status(name)


@router.get("/projects/{name}/models")
async def get_models(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"count": await _manager().get_models_count(name)}


@router.get("/projects/{name}/sources")
async def get_sources(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"count": await _manager().get_sources_count(name)}


@router.get("/projects/{name}/seeds")
async def get_seeds(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"count": await _manager().get_seeds_count(name)}


@router.get("/projects/{name}/snapshots")
async def get_snapshots(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"count": await _manager().get_snapshots_count(name)}


@router.get("/projects/{name}/tests")
async def get_tests(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"count": await _manager().get_tests_count(name)}


@router.get("/projects/{name}/tasks")
async def get_tasks(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"tasks": await _manager().get_tasks(name)}


@router.get("/projects/{name}/packages")
async def get_packages(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    return {"packages": await _manager().get_packages(name)}


@router.post("/projects/{name}/variables")
async def update_variables(
    name: str,
    payload: VariablesPayload,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    try:
        path = await _manager().update_variables(name, payload.variables)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"status": "ok", "path": str(path)}


@router.post("/projects/{name}/profiles")
async def update_profiles(
    name: str,
    payload: ProfilesPayload,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    try:
        path = await _manager().update_profiles(name, payload.profiles)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"status": "ok", "path": str(path)}


@router.post("/projects/{name}/owner")
async def update_owner(
    name: str,
    payload: OwnerPayload,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    try:
        path = await _manager().update_owner(name, payload.owner)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"status": "ok", "path": str(path)}


@router.post("/projects/{name}/rename")
async def rename_project(
    name: str,
    payload: RenamePayload,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    """Copy + 3-part rename (folder, dbt_project.yml name, profiles.yml name).

    Default ``keep_original=false`` = move semantics. Landed as a branch
    + PR — the rename takes effect when the PR merges.
    """
    try:
        return await _manager().rename(
            name,
            payload.new_name,
            keep_original=payload.keep_original,
            create_pr=payload.create_pr,
        )
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/projects/{name}/refresh")
async def refresh_project(
    name: str,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    return await _manager().refresh(name)


@router.post("/projects/{name}/archive")
async def archive_project(
    name: str,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    return await _manager().archive(name)


@router.post("/repository/refresh")
async def repository_refresh(
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    return await _manager().repository_refresh()


@router.delete("/projects/{name}", status_code=204)
async def delete_project(
    name: str,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    try:
        await _manager().delete(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")


@router.delete("/projects/{name}/clean", status_code=204)
async def delete_clean(
    name: str,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    try:
        await _manager().delete_clean(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")


# ---------------------------------------------------------------------------
# Phase 1 — project management surface
# ---------------------------------------------------------------------------


@router.get("/projects/{name}/validation-summary")
async def project_validation_summary(
    name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))
):
    """Cached per-file yamllint summary for the 'clean / N warnings' badges."""
    try:
        return await _manager().validation_summary(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")


@router.get("/projects/validation-summary")
async def projects_validation_summary(
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
):
    """Batch yamllint summaries for the list-page badges (per-project cache)."""
    m = _manager()
    projects = await m.list_projects()
    out: dict[str, Any] = {}
    for p in projects:
        name = p.get("project_name") or p.get("name")
        if not name:
            continue
        try:
            out[name] = await m.validation_summary(name)
        except FileNotFoundError:
            continue
    return {"projects": out}


@router.get("/projects/{name}/summary")
async def project_summary(name: str, _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP))):
    """Info block, DAG list, feature flags, manifest counts, file inventory."""
    try:
        return await _manager().summary(name)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")


@router.get("/projects/{name}/changes")
async def project_changes(
    name: str,
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
):
    """Recent state-changing API calls touching this project (audit log)."""
    rows = await db.execute(
        select(AuditLog)
        .where(AuditLog.path.like(f"%/projects/{safe_name(name)}%"))
        .order_by(AuditLog.at.desc())
        .limit(limit)
    )
    out = []
    for row in rows.scalars().all():
        out.append(
            {
                "at": row.at.isoformat() if row.at else None,
                "actor": row.actor_username or row.actor_sub,
                "method": row.method,
                "path": row.path,
                "status_code": row.status_code,
            }
        )
    return {"project_name": name, "changes": out}


@router.get("/projects/{name}/files/{file_id}")
async def get_config_file(
    name: str,
    file_id: str,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
):
    """One config file: raw + parsed, credential values MASKED."""
    try:
        return await _manager().read_config_file(name, file_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project or file not found")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown file id {file_id!r}")


@router.put("/projects/{name}/files/{file_id}")
async def stage_config_edit(
    name: str,
    file_id: str,
    payload: StageEditPayload,
    principal: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    """Stage a draft edit (``{patches:[{path,value}]}`` or ``{raw}``).

    Comment-preserving; returns the unified diff of the staged change.
    Nothing is written to git until ``POST .../publish``.
    """
    try:
        return await _manager().stage_edit(
            name,
            file_id,
            principal.sub,
            patches=payload.patches,
            raw=payload.raw,
            base_sha=payload.base_sha,
            secret_ops=(
                [op.model_dump() for op in payload.secrets] if payload.secrets else None
            ),
        )
    except DraftConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project or file not found")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown file id {file_id!r}")


@router.get("/projects/{name}/drafts")
async def list_drafts(
    name: str,
    principal: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    return {"drafts": await _manager().list_drafts(name, principal.sub)}


@router.delete("/projects/{name}/drafts/{file_id}")
async def discard_draft(
    name: str,
    file_id: str,
    principal: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    removed = await _manager().discard_draft(name, principal.sub, file_id)
    return {"discarded": removed}


@router.post("/projects/{name}/validate")
async def validate_file(
    name: str,
    payload: ValidatePayload,
    principal: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    """yamllint findings for the staged (or current) file — CI row shape."""
    try:
        return await _manager().validate_draft(name, principal.sub, payload.file_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project or file not found")
    except KeyError:
        raise HTTPException(status_code=404, detail=f"unknown file id {payload.file_id!r}")


@router.post("/projects/{name}/publish")
async def publish_drafts(
    name: str,
    payload: PublishPayload,
    principal: Principal = Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
):
    """Commit all staged drafts on one ``cfg/...`` branch and open the PR.

    Never pushes to the default branch — the change lands via PR merge,
    which is also what triggers the Argo pipeline + f2dc/f2dq regen.
    """
    try:
        return await _manager().publish(
            name,
            principal.sub,
            branch=payload.branch,
            message=payload.message,
            create_pr=payload.create_pr,
        )
    except DraftConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


# ---------------------------------------------------------------------------
# Airflow "Run now" + schema refresh (existing Phase 2 additions)
# ---------------------------------------------------------------------------


def _read_airflow_vars(project_name: str) -> dict[str, Any]:
    """Inner mapping of ``dbt_airflow_variables.yml`` (alias-aware)."""
    m = _manager()
    return m.airflow_vars_inner(m._airflow_vars_doc(project_name))


@router.post("/projects/{name}/run")
async def run_project_dag(
    name: str,
    payload: RunDagPayload | None = None,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
) -> dict[str, Any]:
    """Trigger the project's Airflow DAG (``POST .../dagRuns``)."""
    from app.services.dbt_init.airflow_client import trigger_dag_run

    vars_ = _read_airflow_vars(name)
    dag_id = vars_.get("DAG_ID") or await _manager().get_airflow_dag(name)
    if not dag_id:
        # Convention matching Jinja templates.
        operator = (vars_.get("OPERATOR") or "k8s").lower()
        dag_id = f"{operator}_operator_{name}"
    try:
        result = await trigger_dag_run(dag_id, conf=(payload.conf if payload else None))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Airflow trigger failed: {exc}") from exc
    return {"status": "ok", "dag_id": dag_id, "dag_run": result}


@router.post("/projects/{name}/refresh-schema")
async def refresh_schema(
    name: str,
    _p=Depends(require_group(DATA_PROJECT_MGMT_GROUP)),
    __edit: Principal = Depends(require_can_edit),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Re-run Airbyte→models generation with ``reinit_project=true``."""
    from app.services.dbt_init.project import create_dbt_project

    vars_ = _read_airflow_vars(name)
    operator = await require_dbt_operator_enabled(
        db, normalize_operator_key((vars_.get("OPERATOR") or "k8s").lower())
    )
    connection_ids = vars_.get("AIRBYTE_CONNECTION_ID") or []
    if isinstance(connection_ids, str):
        connection_ids = [connection_ids]
    payload = {
        "dbt_project_name": name,
        "dbt_project_owner": vars_.get("DAG_OWNER") or "Data Platform",
        "project_level": vars_.get("PROJECT_LEVEL") or "PROD",
        "workload_platform": vars_.get("PLATFORM") or "Airflow",
        "branch_name": f"DD_REINIT_{name}",
        "reinit_project": True,
        "airbyte_workspace_id": vars_.get("AIRBYTE_WORKSPACE_ID"),
        "airbyte_connection_id": connection_ids,
        "airbyte_replication_flag": str(vars_.get("AIRBYTE_REPLICATION_FLAG", "")).lower()
        in {"true", "1"},
        "data_warehouse_platform": vars_.get("DATA_WAREHOUSE_PLATFORM") or "bigquery",
        "gcp_project_id": vars_.get("PROJECT_ID"),
        "platform_namespace": vars_.get("NAMESPACE") or "data-orchestration",
        "operator": operator,
        "dbt_dag_schedule_interval": vars_.get("DAG_SCHEDULE_INTERVAL") or "@once",
        "init_version": "2",
    }
    result = await create_dbt_project(operator, payload)
    if not result.get("success"):
        raise HTTPException(
            status_code=422,
            detail=result.get("error_message") or "schema refresh failed",
        )
    return result
