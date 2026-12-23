"""Server-side session store API.

Exposes a tiny CRUD over the Redis-backed ``RedisSessionStore`` so the
SPA (or curl) can verify that session state survives pod restarts.
"""
from __future__ import annotations

import logging

from typing import Any, Dict

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.deps import Principal
from app.security.keycloak import get_current_principal
from app.services.session_store import get_session_store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/session", tags=["session"])


class SessionPayload(BaseModel):
    data: Dict[str, Any]


@router.get("")
async def read_session(
    principal: Principal = Depends(get_current_principal),
) -> Dict[str, Any]:
    """Return the current user's server-side session blob."""
    store = get_session_store()
    value = await store.get(principal.sub)
    return {"backend": store.backend_name(), "data": value}


@router.put("")
async def write_session(
    payload: SessionPayload,
    principal: Principal = Depends(get_current_principal),
) -> Dict[str, Any]:
    """Replace the current user's server-side session blob."""
    store = get_session_store()
    await store.set(principal.sub, payload.data)
    return {"backend": store.backend_name(), "ok": True}


@router.delete("")
async def clear_session(
    principal: Principal = Depends(get_current_principal),
) -> Dict[str, Any]:
    """Drop the current user's server-side session."""
    store = get_session_store()
    await store.delete(principal.sub)
    return {"backend": store.backend_name(), "ok": True}


@router.get("/_health")
async def session_health() -> Dict[str, Any]:
    """Diagnostic — returns the backend name + a ping."""
    store = get_session_store()
    if store.redis_host:
        client = await store._get_redis()
        if client is not None:
            try:
                pong = await client.ping()
                return {"backend": "redis", "ping": bool(pong)}
            except Exception as exc:  # noqa: BLE001
                logger.warning("session health: redis ping failed: %s", exc)
                return {"backend": "in-process", "reason": "redis_error"}
        return {"backend": "in-process", "reason": "redis_unreachable"}
    return {"backend": "in-process", "reason": "no_redis_host_configured"}
