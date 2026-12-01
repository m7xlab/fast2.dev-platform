"""Audit middleware — logs every state-changing API call to ``audit_log``."""
from __future__ import annotations

import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.db import SessionLocal
from app.models.audit import AuditLog

logger = logging.getLogger("control_plane.audit")


class AuditMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        try:
            if request.method in {"POST", "PUT", "PATCH", "DELETE"} and response.status_code < 500:
                principal = getattr(request.state, "principal", None)
                async with SessionLocal() as s:
                    s.add(
                        AuditLog(
                            actor_sub=principal.sub if principal else None,
                            actor_username=principal.username if principal else None,
                            method=request.method,
                            path=str(request.url.path),
                            status_code=response.status_code,
                            ip=(request.client.host if request.client else None),
                            user_agent=(request.headers.get("user-agent") or "")[:512],
                            extra={},
                        )
                    )
                    await s.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning("audit middleware swallowed error: %s", exc)
        return response
