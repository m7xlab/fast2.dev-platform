"""F2DQ / quality router — BACKWARD-COMPAT ALIAS.

The canonical router lives in ``app/routers/f2dq.py`` and is mounted
under ``/api/f2dq/*``. This file makes the historical ``/api/quality/*``
prefix continue to serve the same handlers — the same paths
re-rendered under the ``/api/quality`` prefix — without duplicating any
handler bodies.

To rename an endpoint in the future, edit ``app.routers.f2dq`` ONLY —
this module will follow.

Implementation note: we expose ``routes_to_mount`` — a flat list of
``APIRoute`` instances — that ``app/main.py`` iterates and adds to the
parent ``FastAPI`` instance via ``app.add_api_route(...)``. We can't use
a sub-``APIRouter(prefix=...)`` because each f2dq route already has its
full path baked in (with ``/api/f2dq`` prefix from the canonical
router); mounting that under a nested prefix would produce paths like
``/api/quality/api/f2dq/projects`` instead of ``/api/quality/projects``.
"""
from __future__ import annotations

from fastapi.routing import APIRoute

from app.routers.f2dq import router as _f2dq_router


def _build_legacy_routes() -> list[APIRoute]:
    out: list[APIRoute] = []
    for _route in _f2dq_router.routes:
        if not isinstance(_route, APIRoute):
            # WebSocketRoute / Mount — keep as-is so future additions
            # alias automatically. Unused today by f2dq.
            out.append(_route)
            continue
        legacy_path = _route.path.replace("/api/f2dq", "/api/quality", 1)
        if not legacy_path.startswith("/api/quality"):
            # Defensive: if a future route uses an exotic prefix, skip
            # rather than expose a broken path under /api/quality/*.
            continue
        out.append(
            APIRoute(
                path=legacy_path,
                endpoint=_route.endpoint,
                methods=_route.methods,
                response_model=_route.response_model,
                status_code=_route.status_code,
                tags=["quality (legacy)"],
                summary=_route.summary,
                description=_route.description,
                response_description=_route.response_description,
                deprecated=_route.deprecated,
                include_in_schema=_route.include_in_schema,
                name=_route.name,
                operation_id=_route.operation_id,
            )
        )
    return out


# Public API used by app/main.py. ``routes_to_mount`` is a flat list of
# APIRoute objects with the prefix rewritten to ``/api/quality``; main.py
# iterates it and calls ``app.add_api_route(...)`` for each.
routes_to_mount = _build_legacy_routes()
