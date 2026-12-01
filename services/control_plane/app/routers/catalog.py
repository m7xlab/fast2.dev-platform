"""Catalog router — ALIAS SHIM.

The catalog surface lives under the ``/api/f2dc/*`` prefix
(fork of the upstream ``dbdocs`` Python CLI, MIT-licensed). The previous
Stage-8 endpoints mounted under ``/api/catalog/*`` — which were an
in-memory manifest-ingestion surface used by the legacy
``DataCatalog.tsx`` SPA — have been superseded.

The canonical router is now ``app/routers/f2dc.py``. This file is kept
as a thin re-export so any older SPA bundles, curl scripts, or external
integrations that still point at ``/api/catalog/...`` keep working
unchanged. The exact endpoint shapes are different (the legacy
``/projects/{id}/manifest`` ingest path was specific to the old
in-memory dict) — the new f2dc surface is name-keyed (``/projects/{name}``)
and exposes ``/files/{filename}`` for the iframe payload.

To change an endpoint in the future, edit ``app.routers.f2dc`` ONLY —
this module will follow.

Implementation note: we expose ``routes_to_mount`` — a flat list of
``APIRoute`` instances — that ``app/main.py`` iterates and adds to the
parent ``FastAPI`` instance via ``app.add_api_route(...)``. We can't use
a sub-``APIRouter(prefix=...)`` because each f2dc route already has its
full path baked in (with ``/api/f2dc`` prefix from the canonical
router); mounting that under a nested prefix would produce paths like
``/api/catalog/api/f2dc/projects`` instead of ``/api/catalog/projects``.
This mirrors the ``app.routers.quality`` shim pattern.
"""
from __future__ import annotations

from fastapi.routing import APIRoute

from app.routers.f2dc import router as _f2dc_router


def _build_legacy_routes() -> list[APIRoute]:
    out: list[APIRoute] = []
    for _route in _f2dc_router.routes:
        if not isinstance(_route, APIRoute):
            # WebSocketRoute / Mount — keep as-is so future additions
            # alias automatically. Unused today by f2dc.
            out.append(_route)
            continue
        legacy_path = _route.path.replace("/api/f2dc", "/api/catalog", 1)
        if not legacy_path.startswith("/api/catalog"):
            # Defensive: if a future route uses an exotic prefix, skip
            # rather than expose a broken path under /api/catalog/*.
            continue
        out.append(
            APIRoute(
                path=legacy_path,
                endpoint=_route.endpoint,
                methods=_route.methods,
                response_model=_route.response_model,
                status_code=_route.status_code,
                tags=["catalog (legacy)"],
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
# APIRoute objects with the prefix rewritten to ``/api/catalog``;
# main.py iterates it and calls ``app.add_api_route(...)`` for each.
routes_to_mount = _build_legacy_routes()
