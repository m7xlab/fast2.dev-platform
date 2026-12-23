"""Data streaming pipelines, mounted under ``/api/streaming``.

Available only when the platform was deployed with the streaming engine
(``streaming_available``); otherwise every endpoint answers 404 and the SPA
hides the Data Streaming entries. Pipelines are CDC jobs submitted to the
SeaTunnel Zeta REST API; source credentials are kept in Vault and are never
returned by this API.
"""
from __future__ import annotations

import asyncio

import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_db
from app.deps import Principal, require_can_edit, require_group
from app.models.streaming import StreamingPipeline
from app.security.rbac_map import DATA_STREAMING_GROUP
from app.services.streaming import connectors, discovery, seatunnel, streaming_available
from app.services.streaming import motherduck
from app.services.streaming import vault as vault_store

logger = logging.getLogger("control_plane.streaming")
router = APIRouter(prefix="/api/streaming", tags=["streaming"])

_NAME = re.compile(r"^[a-z][a-z0-9_]{1,48}[a-z0-9]$")
_member = require_group(DATA_STREAMING_GROUP)


def _editor(principal: Principal = Depends(_member)) -> Principal:
    return require_can_edit(principal)

_ACTIVE_STATES = {"RUNNING", "PENDING", "SCHEDULED", "DOING_SAVEPOINT", "CANCELING", "FAILING"}
_STOP_WAIT_ATTEMPTS = 10
_STOP_WAIT_SECONDS = 2.0


def _require_available() -> None:
    if not streaming_available():
        raise HTTPException(status_code=404, detail="Data streaming is not enabled for this platform")


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=1024)


class PipelineIn(BaseModel):
    name: str
    description: str | None = Field(default=None, max_length=500)
    source_type: str
    source: dict[str, Any]
    sink: dict[str, Any] = Field(default_factory=dict)
    credentials: Credentials
    start: bool = True


class DiscoverIn(BaseModel):
    source_type: str
    source: dict[str, Any]
    credentials: Credentials


def _payload(row: StreamingPipeline, status: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {
        "name": row.name,
        "description": row.description,
        "source_type": row.source_type,
        "source": row.source_config,
        "sink_type": row.sink_type,
        "sink": row.sink_config,
        "job_id": row.job_id,
        "desired_state": row.desired_state,
        "last_error": row.last_error,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
    if status is not None:
        out["status"] = status
    return out


async def _job_status(row: StreamingPipeline) -> dict[str, Any]:
    if not row.job_id:
        return {"state": "NOT_STARTED"}
    try:
        info = await seatunnel.job_info(row.job_id)
    except seatunnel.SeaTunnelError as exc:
        return {"state": "UNKNOWN", "error": str(exc)}
    metrics = info.get("metrics") or {}
    return {
        "state": info.get("jobStatus") or "UNKNOWN",
        "created": info.get("createTime"),
        "finished": info.get("finishedTime") or info.get("finishTime"),
        "error": (info.get("errorMsg") or None) and str(info["errorMsg"])[:2000],
        "rows_read": metrics.get("SourceReceivedCount"),
        "rows_written": metrics.get("SinkWriteCount"),
    }


async def _get(db: AsyncSession, name: str) -> StreamingPipeline:
    row = await db.get(StreamingPipeline, name)
    if row is None:
        raise HTTPException(status_code=404, detail="pipeline not found")
    return row


async def _start(row: StreamingPipeline) -> None:
    try:
        credentials = await vault_store.read_connection(row.name)
        blocked = await discovery.blocked_tables(
            row.source_type, row.source_config, credentials["username"], credentials["password"]
        )
        if blocked:
            listed = "; ".join(f"{t['name']} ({t['blocked']})" for t in blocked[:20])
            raise connectors.InvalidPipeline(
                f"{len(blocked)} chosen table{'' if len(blocked) == 1 else 's'} cannot be streamed, "
                f"remove {'it' if len(blocked) == 1 else 'them'} from the pipeline: {listed}"
            )
        if row.sink_type == "motherduck":
            await motherduck.ensure_schemas(
                row.sink_config["project"],
                connectors.target_schemas(row.sink_config, row.source_config["tables"]),
            )
        job = connectors.build_job(
            name=row.name,
            source_type=row.source_type,
            source=row.source_config,
            sink_type=row.sink_type,
            sink=row.sink_config,
            credentials=credentials,
        )
        result = await seatunnel.submit_job(job, job_name=row.name, restore_job_id=row.job_id)
    except (
        vault_store.VaultError, connectors.InvalidPipeline, seatunnel.SeaTunnelError, motherduck.MotherDuckError
    ) as exc:
        row.last_error = str(exc)[:2000]
        raise HTTPException(status_code=502, detail=row.last_error) from exc
    row.job_id = str(result["jobId"])
    row.desired_state = "running"
    row.last_error = None


@router.get("/config", dependencies=[Depends(_require_available)])
async def get_config(_: Principal = Depends(_member)) -> dict[str, Any]:
    sink = connectors.sink_for_warehouse()
    engine: dict[str, Any]
    try:
        info = await seatunnel.overview()
        engine = {
            "reachable": True,
            "version": info.get("projectVersion"),
            "workers": info.get("workers"),
            "running_jobs": info.get("runningJobs"),
            "failed_jobs": info.get("failedJobs"),
        }
    except seatunnel.SeaTunnelError as exc:
        engine = {"reachable": False, "error": str(exc)}
    return {
        "warehouse": settings.platform_dwh,
        "ui_url": settings.data_streaming_url,
        "engine": engine,
        "sources": [s.describe() for s in connectors.SOURCES.values()],
        "sink": sink.describe() if sink else None,
        "startup_modes": list(connectors.STARTUP_MODES),
    }


@router.get("/pipelines", dependencies=[Depends(_require_available)])
async def list_pipelines(_: Principal = Depends(_member), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    rows = (await db.execute(select(StreamingPipeline).order_by(StreamingPipeline.name))).scalars().all()
    return {"pipelines": [_payload(r, await _job_status(r)) for r in rows]}


@router.get("/pipelines/{name}", dependencies=[Depends(_require_available)])
async def get_pipeline(name: str, _: Principal = Depends(_member), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    row = await _get(db, name)
    return _payload(row, await _job_status(row))


@router.post("/pipelines", status_code=201, dependencies=[Depends(_require_available)])
async def create_pipeline(
    body: PipelineIn, principal: Principal = Depends(_editor), db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    if not _NAME.match(body.name):
        raise HTTPException(
            status_code=422, detail="name must be 3-50 lowercase letters, digits or underscores, starting with a letter"
        )
    sink = connectors.sink_for_warehouse()
    if sink is None:
        raise HTTPException(status_code=422, detail=f"streaming into {settings.platform_dwh} is not supported yet")
    if await db.get(StreamingPipeline, body.name) is not None:
        raise HTTPException(status_code=409, detail="a pipeline with this name already exists")
    try:
        source_cfg = connectors.normalize_source(body.source_type, body.source, body.name)
        sink_cfg = sink.normalize(body.sink)
        sink_cfg["dataset_per_schema"] = connectors.SOURCES[body.source_type].has_schema
    except connectors.InvalidPipeline as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        await vault_store.write_connection(
            body.name,
            {"username": body.credentials.username, "password": body.credentials.password.get_secret_value()},
        )
    except vault_store.VaultError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    row = StreamingPipeline(
        name=body.name,
        description=body.description,
        source_type=body.source_type,
        source_config=source_cfg,
        sink_type=sink.key,
        sink_config=sink_cfg,
        desired_state="stopped",
        created_by=principal.username,
        updated_by=principal.username,
    )
    db.add(row)
    start_error: str | None = None
    if body.start:
        try:
            await _start(row)
        except HTTPException as exc:
            start_error = str(exc.detail)
    await db.commit()
    await db.refresh(row)
    logger.info("streaming pipeline %s created by %s (started=%s)", row.name, principal.username, row.job_id is not None)
    out = _payload(row)
    out["start_error"] = start_error
    return out


@router.post("/test-connection", dependencies=[Depends(_require_available)])
async def test_connection(body: DiscoverIn, _: Principal = Depends(_editor)) -> dict[str, Any]:
    try:
        checks = await discovery.check_connection(
            body.source_type,
            body.source,
            body.credentials.username,
            body.credentials.password.get_secret_value(),
        )
    except connectors.InvalidPipeline as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": all(c["status"] != "fail" for c in checks), "checks": checks}


@router.post("/discover-tables", dependencies=[Depends(_require_available)])
async def discover_tables(body: DiscoverIn, _: Principal = Depends(_editor)) -> dict[str, Any]:
    try:
        tables = await discovery.list_tables(
            body.source_type,
            body.source,
            body.credentials.username,
            body.credentials.password.get_secret_value(),
        )
    except connectors.InvalidPipeline as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except discovery.DiscoveryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"tables": tables}


@router.post("/pipelines/{name}/start", dependencies=[Depends(_require_available)])
async def start_pipeline(
    name: str, principal: Principal = Depends(_editor), db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    row = await _get(db, name)
    status = await _job_status(row)
    if status["state"] in {"RUNNING", "PENDING", "SCHEDULED", "DOING_SAVEPOINT"}:
        raise HTTPException(status_code=409, detail="pipeline is already running")
    row.updated_by = principal.username
    row.desired_state = "starting"
    await db.commit()
    await db.refresh(row)
    try:
        await _start(row)
    except BaseException:
        row.desired_state = "stopped"
        raise
    finally:
        await db.commit()
    await db.refresh(row)
    return _payload(row, await _job_status(row))


@router.post("/pipelines/{name}/stop", dependencies=[Depends(_require_available)])
async def stop_pipeline(
    name: str,
    force: bool = False,
    principal: Principal = Depends(_editor),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    row = await _get(db, name)
    if not row.job_id:
        raise HTTPException(status_code=409, detail="pipeline was never started")
    try:
        await seatunnel.stop_job(row.job_id, savepoint=not force)
    except seatunnel.SeaTunnelError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    row.desired_state = "stopped"
    row.updated_by = principal.username
    await db.commit()
    await db.refresh(row)
    status = await _job_status(row)
    for _ in range(_STOP_WAIT_ATTEMPTS):
        if status["state"] not in _ACTIVE_STATES:
            break
        await asyncio.sleep(_STOP_WAIT_SECONDS)
        status = await _job_status(row)
    return _payload(row, status)


@router.delete("/pipelines/{name}", dependencies=[Depends(_require_available)])
async def delete_pipeline(
    name: str, principal: Principal = Depends(_editor), db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    row = await _get(db, name)
    status = await _job_status(row)
    if status["state"] in {"RUNNING", "PENDING", "SCHEDULED", "DOING_SAVEPOINT"}:
        try:
            await seatunnel.stop_job(row.job_id or "", savepoint=False)
        except seatunnel.SeaTunnelError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        await vault_store.delete_connection(name)
    except vault_store.VaultError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    await db.delete(row)
    await db.commit()
    logger.info("streaming pipeline %s deleted by %s", name, principal.username)
    return {"deleted": name}
