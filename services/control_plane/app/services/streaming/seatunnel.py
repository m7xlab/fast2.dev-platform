"""Client for the SeaTunnel Zeta REST API v2 (in-cluster master service, Basic auth)."""
from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import settings

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_SUBMIT_TIMEOUT = httpx.Timeout(300.0, connect=5.0)
_CAUSE = "ErrorDescription:["
FINISHED_STATES = ("FINISHED", "CANCELED", "FAILED", "SAVEPOINT_DONE", "UNKNOWABLE")


class SeaTunnelError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def _auth() -> httpx.BasicAuth | None:
    if settings.seatunnel_rest_user and settings.seatunnel_rest_password:
        return httpx.BasicAuth(settings.seatunnel_rest_user, settings.seatunnel_rest_password.get_secret_value())
    return None


def _engine_error(status: int, text: str) -> str:
    message = text
    try:
        body = json.loads(text)
        if isinstance(body, dict) and body.get("message"):
            message = str(body["message"])
    except ValueError:
        pass
    if _CAUSE in message:
        message = message.rsplit(_CAUSE, 1)[1].split("\n")[0].split("\tat ")[0].strip().removesuffix("]")
    message = " ".join(message.split())
    if "Factory initialize failed" in message:
        message += " The engine log (Engine console) has the cause."
    return f"streaming engine answered {status}: {message[:1500]}"


async def _request(method: str, path: str, *, timeout: httpx.Timeout = _TIMEOUT, **kwargs: Any) -> Any:
    base = (settings.seatunnel_internal_url or "").rstrip("/")
    if not base:
        raise SeaTunnelError("streaming engine is not configured", 503)
    try:
        async with httpx.AsyncClient(base_url=base, auth=_auth(), timeout=timeout) as client:
            res = await client.request(method, path, **kwargs)
    except httpx.TimeoutException as exc:
        raise SeaTunnelError(
            f"the streaming engine did not answer within {int(timeout.read or 0)} seconds", 504
        ) from exc
    except httpx.HTTPError as exc:
        raise SeaTunnelError(f"streaming engine unreachable: {type(exc).__name__}") from exc
    if res.status_code >= 400:
        raise SeaTunnelError(_engine_error(res.status_code, res.text))
    if not res.content:
        return {}
    try:
        return res.json()
    except ValueError as exc:
        raise SeaTunnelError("streaming engine returned a non-JSON answer") from exc


async def overview() -> dict[str, Any]:
    return await _request("GET", "/overview")


async def job_info(job_id: str) -> dict[str, Any]:
    return await _request("GET", f"/job-info/{job_id}")


async def submit_job(config: dict[str, Any], *, job_name: str, restore_job_id: str | None = None) -> dict[str, Any]:
    params: dict[str, str] = {"jobName": job_name}
    if restore_job_id:
        params["jobId"] = restore_job_id
        params["isStartWithSavePoint"] = "true"
    body = await _request("POST", "/submit-job", timeout=_SUBMIT_TIMEOUT, params=params, json=config)
    if not isinstance(body, dict) or not body.get("jobId"):
        raise SeaTunnelError(f"job was not accepted: {str(body)[:300]}")
    return body


async def stop_job(job_id: str, *, savepoint: bool = True) -> dict[str, Any]:
    return await _request("POST", "/stop-job", json={"jobId": int(job_id), "isStopWithSavePoint": savepoint})
