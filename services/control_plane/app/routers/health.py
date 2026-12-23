"""Health/readiness/liveness endpoints.

Originally modelled on the removed legacy User Console /health probe.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

from app.config import settings
from app.db import SessionLocal

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness probe")
def health() -> dict:
    return {
        "status": "ok",
        "service": "control-plane",
        "env": settings.app_env,
        "customer": settings.customer,
    }


@router.get("/ready", summary="Readiness probe (DB + Keycloak JWKS + subsystems)")
async def ready(request: Request, response: Response) -> dict:
    checks: dict[str, str] = {}

    # DB
    try:
        async with SessionLocal() as s:
            await s.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("ready: postgres check failed: %s", exc)
        checks["postgres"] = "error"

    # Keycloak JWKS
    from app.security.keycloak import _load_jwks  # noqa: PLC0415

    try:
        await _load_jwks()
        checks["keycloak"] = "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("ready: keycloak check failed: %s", exc)
        checks["keycloak"] = "error"

    # Surface every subsystem that ``lifespan()`` recorded.
    # ``app.state.ready`` is the single source of truth: it's True only
    # when every non-skipped subsystem (apscheduler, kube, f2dq, f2dc,
    # alembic) reported ``ok``. Skipped subsystems (e.g. alembic in
    # production where ``RUN_MIGRATIONS_ON_STARTUP=false``) don't flip
    # the gate. The k8s readiness probe maps a 503 to ``0/1`` → pod
    # removed from Service endpoints until the operator fixes the root
    # cause and the pod rolls.
    subsystem_health: dict[str, str] = getattr(
        request.app.state, "subsystem_health", {}
    ) or {}
    checks.update(subsystem_health)
    # ``postgres`` and ``keycloak`` are live probes, so they MUST be ok.
    # Subsystem health values include ``ok`` (good), ``skipped`` (dev /
    # chart disabled — fine), or an error string (bad). Anything other
    # than those three is treated as a failure.
    live_ok = checks.get("postgres") == "ok" and checks.get("keycloak") == "ok"
    subsystem_ok = all(
        v == "ok" or v == "skipped" or v.startswith("ok ") for v in subsystem_health.values()
    )
    overall_ok = bool(getattr(request.app.state, "ready", True)) and live_ok and subsystem_ok
    if not overall_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "ready" if overall_ok else "degraded",
        "checks": checks,
    }
