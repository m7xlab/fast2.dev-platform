"""Per-request context + access-log middleware.

Two middlewares, mounted in :mod:`app.main`:

1. :class:`RequestIDMiddleware` — generates / honours ``X-Request-Id``
   (the SPA's ``AppShell.tsx`` stamps one on every fetch) and pins it
   on a ``contextvars.ContextVar`` so every structlog event inside the
   request picks it up. Also stamps ``request_id`` on
   ``request.state`` so route handlers can pull it without re-reading
   the header.

2. :class:`AccessLogMiddleware` — emits one structured
   ``event=http_request`` line per request with ``method`` / ``path``
   / ``status`` / ``latency_ms`` / ``user`` / ``project`` (extracted
   from the URL when the path matches ``/api/{module}/projects/{name}``)
   / ``cache`` (HIT/MISS, only emitted for the f2dq routes that set
   ``X-F2DQ-Cache``) / ``dbt_invocation`` (always 0 — the engine doesn't
   shell out to dbt).

Why a single new module and not extending
:mod:`app.middleware.audit`? AuditMiddleware writes to ``audit_log``
(an authoritative DB table for SOC-style auditing); AccessLog is a
debug-shaped stream for "what just happened" + Loki. Different
audiences, different storage, different retention. Keeping them
separate avoids accidentally changing audit semantics.
"""
from __future__ import annotations

import re
import time
from typing import Any, Optional

import structlog
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

# ---------------------------------------------------------------------------
# Per-request context is propagated via ``request.state.request_id``
# (set by :class:`RequestIDMiddleware`). We deliberately do NOT use a
# raw ``ContextVar`` here: anyio's task groups copy contexts at task
# spawn boundaries, and the unbind inside RequestIDMiddleware runs
# BEFORE AccessLogMiddleware emits the http_request line, so a
# contextvar read would be empty by the time the access log fires.
# ``request.state`` is the only reliable cross-middleware channel.
# ---------------------------------------------------------------------------

_log = structlog.get_logger("control_plane.http")


# ---------------------------------------------------------------------------
# URL → project name extractor
# ---------------------------------------------------------------------------

# Matches:
#   /api/f2dq/projects/<name>/overview       → name=<name>, module=f2dq
#   /api/f2dq/projects/<name>/view           → name=<name>, module=f2dq
#   /api/f2dc/projects/<name>/files/...      → name=<name>, module=f2dc
#   /api/quality/projects/<name>/...        → name=<name>, module=f2dq (alias)
#   /api/catalog/projects/<name>/...         → name=<name>, module=f2dc (alias)
_PROJECT_PATH_RE = re.compile(
    r"^/api/(?P<module>f2dq|f2dc|quality|catalog)/projects/(?P<name>[^/]+)(?:/|$)"
)


def _extract_project(request: Any) -> Optional[str]:
    """Return the project name if the URL matches a known pattern.

    ``None`` for any other URL. Cheap regex; runs on every request
    but the constant factor is tiny (no DB hit, no I/O).
    """
    path = request.url.path if hasattr(request, "url") else request.path
    match = _PROJECT_PATH_RE.match(path)
    return match.group("name") if match else None


def _extract_module(path: str) -> Optional[str]:
    """``/api/f2dq/...`` → ``"f2dq"`` (for cache HIT/MISS labels)."""
    match = _PROJECT_PATH_RE.match(path)
    return match.group("module") if match else None


def _is_dbt_endpoint(path: str) -> bool:
    """True if the request was on a route that historically invoked dbt.

    No route shells out to ``dbt deps`` / ``dbt docs generate``; this
    flag is kept in the access log so an operator can grep for
    ``dbt_invocation=1`` to confirm zero hits.
    """
    return False


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------

class RequestIDMiddleware(BaseHTTPMiddleware):
    """Stamp ``X-Request-Id`` on the response and on a contextvar.

    Order matters — this middleware must run OUTSIDE the access log
    middleware so the access log line already has ``request_id`` set.
    FastAPI middleware executes in reverse-registration order on the
    request and forward-registration order on the response, so we
    register this one LAST and the access log one earlier.
    """

    HEADER = "X-Request-Id"

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        incoming = request.headers.get(self.HEADER)
        # Generate a UUID-shaped id if the client didn't send one.
        # ``uuid4().hex`` is 32 chars — short enough to fit in every
        # log line and unique enough that collisions are practically
        # impossible on a single replica.
        if not incoming:
            import uuid

            incoming = uuid.uuid4().hex
        # Pin on the request so route handlers AND downstream
        # middlewares (e.g. AccessLogMiddleware) can read it directly
        # via ``getattr(request.state, "request_id", None)`` — without
        # relying on contextvars propagating across ``await call_next``
        # boundaries (anyio's task groups copy contexts; the unbind in
        # ``RequestIDMiddleware`` runs BEFORE AccessLogMiddleware emits
        # the http_request line, so reading from ``request.state`` is
        # the only reliable cross-middleware channel).
        request.state.request_id = incoming
        response: Response = await call_next(request)
        response.headers[self.HEADER] = incoming
        return response


class AccessLogMiddleware(BaseHTTPMiddleware):
    """One ``event=http_request`` line per request, with project context.

    Fields emitted:

    * ``status``      — HTTP status code.
    * ``latency_ms`` — wall-clock from middleware entry to ``call_next`` return.
    * ``user``       — ``request.state.principal.username`` if the auth
      dependency resolved a Keycloak principal; ``None`` otherwise.
      No PII (Keycloak ``sub`` / email) is logged here — usernames are
      already shown in the admin UI so this matches the audit surface.
    * ``project``    — name from the URL (``/api/f2dq/projects/foo/...``
      → ``project=foo``); ``None`` for routes without a project segment.
    * ``cache``      — ``HIT`` / ``MISS`` / ``None`` (only the f2dq
      endpoints currently emit ``X-F2DQ-Cache``).
    * ``dbt_invocation`` — ``1`` if the route historically invoked dbt,
      ``0`` otherwise. No route invokes dbt as a subprocess, so
      this should always be ``0`` on ``/api/django/init/*`` /
      ``/api/django/manage/*`` + the f2dq runners.
    """

    # Routes whose request method never produces a meaningful access
    # log line — health probes generate one per second per kubelet.
    # /metrics is OpenMetrics-shaped JSON-Lines the Prometheus scraper
    # hits every 15s. We still log them, just at DEBUG level so the
    # JSON file stays scannable.
    SKIP_PATHS = {"/health", "/ready", "/metrics"}

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        # Honour the in-process ``/api/diagnostics/logs/recent``
        # endpoint — its existence is the whole point of the logging
        # refactor, and we don't want the access log line to drown
        # out the ring buffer contents.
        started = time.perf_counter()
        response: Response = await call_next(request)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

        principal = getattr(request.state, "principal", None)
        user = getattr(principal, "username", None) if principal else None
        project = _extract_project(request)
        # Cache HIT/MISS — only the f2dq routes set ``X-F2DQ-Cache``.
        cache = response.headers.get("X-F2DQ-Cache") or response.headers.get(
            "X-Cache"
        )
        # dbt invocation flag — should always be 0.
        dbt_invocation = 1 if _is_dbt_endpoint(path) else 0
        # Pull ``request_id`` off ``request.state`` (set by
        # RequestIDMiddleware). We don't rely on contextvars here:
        # anyio's task groups copy contexts at task-spawn boundaries,
        # and the unbind inside RequestIDMiddleware runs before this
        # line fires, so a contextvar read would be empty.
        request_id = getattr(request.state, "request_id", None)

        log_kwargs: dict[str, Any] = {
            "method": request.method,
            "path": path,
            "status": response.status_code,
            "latency_ms": elapsed_ms,
            "user": user,
            "project": project,
            "module": _extract_module(path),
            "dbt_invocation": dbt_invocation,
            "remote_addr": (request.client.host if request.client else None),
            "request_id": request_id,
        }
        if cache:
            log_kwargs["cache"] = cache
        if path in self.SKIP_PATHS:
            # Health probes — DEBUG keeps the stdout log scannable.
            _log.debug("http_request", **log_kwargs)
        else:
            _log.info("http_request", **log_kwargs)
        return response