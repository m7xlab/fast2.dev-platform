"""``/api/diagnostics/*`` — UI-friendly "what just happened" surface.

The CP process keeps an in-memory ring buffer of the last N log events
(``collections.deque(maxlen=2000)`` — see :mod:`app.logging_.config`).
This router exposes two read endpoints so a user with the Admin role
can see what the pod has been doing without round-tripping through
Loki / Grafana.

Endpoints
--------

* ``GET /api/diagnostics/logs/recent?since=5m&limit=200`` — return the
  last ``limit`` (default 200, max 2000) events emitted in the last
  ``since`` window (default 5 min, ISO-8601 duration shorthand
  ``30s``, ``5m``, ``1h``, ``2d``). The response is a JSON array of
  event dicts in chronological order (oldest first). Used by the SPA
  "Live Logs" tab.
* ``GET /api/diagnostics/logs/buffer-stats`` — return the ring buffer
  size / maxlen / OTel exporter attachment flag. Used by the SPA to
  render a "logs are being captured" badge.

RBAC
----
Same as other admin endpoints: ``require_admin`` (Keycloak ``Admin``
group OR ``admin`` / ``admin`` realm role). The endpoint is
intentionally auth-gated — internal log lines can include user
sub-claim context, project names, and request paths that an external
party should not see.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query

from app.deps import require_admin
from app.logging_.config import (
    LOG_BUFFER_MAXLEN,
    _LOG_BUFFER_LOCK,
    get_log_buffer,
    is_otel_log_exporter_attached,
)
from app.security.keycloak import Principal

router = APIRouter(prefix="/api/diagnostics", tags=["diagnostics"])

# ---------------------------------------------------------------------------
# Duration shorthand parser
# ---------------------------------------------------------------------------

_DURATION_RE = re.compile(r"^\s*(?P<n>\d+)\s*(?P<unit>s|m|h|d)\s*$")


def _parse_since(value: str) -> timedelta:
    """Parse ``"30s"``, ``"5m"``, ``"1h"``, ``"2d"`` into a timedelta.

    Falls back to ``timedelta(minutes=5)`` for any unparseable input —
    the endpoint is a UX surface, never crash on a malformed query
    param.
    """
    match = _DURATION_RE.match(value or "")
    if not match:
        return timedelta(minutes=5)
    n = int(match.group("n"))
    unit = match.group("unit")
    if unit == "s":
        return timedelta(seconds=n)
    if unit == "m":
        return timedelta(minutes=n)
    if unit == "h":
        return timedelta(hours=n)
    if unit == "d":
        return timedelta(days=n)
    return timedelta(minutes=5)


def _parse_ts(value: Any) -> Optional[datetime]:
    """Best-effort parse of an ISO-8601 ``ts`` string from a log event.

    Returns ``None`` if the value is missing or unparseable — we use
    that to mean "always include" so a malformed timestamp never hides a
    log line.
    """
    if not isinstance(value, str):
        return None
    try:
        # Python's ``fromisoformat`` accepts a trailing ``Z`` only in
        # 3.11+. We're on 3.12, so the ``Z`` → ``+00:00`` rewrite is
        # belt-and-braces.
        cleaned = value.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/logs/recent", summary="Recent in-process log lines")
def admin_get_recent_logs(
    since: str = Query(
        "5m",
        description="Duration window (e.g. ``30s``, ``5m``, ``1h``, ``2d``).",
    ),
    limit: int = Query(
        200,
        ge=1,
        le=LOG_BUFFER_MAXLEN,
        description=f"Maximum events to return (max {LOG_BUFFER_MAXLEN}).",
    ),
    level: Optional[str] = Query(
        None,
        description="Minimum level filter (e.g. ``info``, ``warning``).",
    ),
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Return the last ``limit`` log lines emitted in the last ``since`` window.

    The response shape::

        {
          "since_seconds": 300,
          "count": 42,
          "buffer_maxlen": 2000,
          "buffer_size": 123,
          "otel_exporter_attached": true,
          "events": [ {"ts": "...", "level": "info", ...}, ... ]
        }
    """
    window = _parse_since(since)
    now = datetime.now(timezone.utc)
    cutoff = now - window

    # Snapshot under lock so a parallel append can't mutate the deque
    # mid-iteration. ``deque`` itself is thread-safe at the C level for
    # append/pop but iteration + a concurrent evict can still surprise
    # us, so we take the same lock the producer uses.
    buffer = get_log_buffer()
    with _LOG_BUFFER_LOCK:
        snapshot = list(buffer)

    # Apply the since + level filters in chronological order.
    min_level = (level or "").strip().lower()
    _level_rank = {
        "debug": 10,
        "info": 20,
        "warning": 30,
        "warn": 30,
        "error": 40,
        "critical": 50,
    }
    min_rank = _level_rank.get(min_level, 0)
    filtered: list[dict[str, Any]] = []
    for event in snapshot:
        ts = _parse_ts(event.get("ts"))
        if ts is not None and ts < cutoff:
            continue
        if min_rank:
            evt_level = str(event.get("level", "")).lower()
            if _level_rank.get(evt_level, 0) < min_rank:
                continue
        filtered.append(event)
    # Honor ``limit`` — return the most-recent ``limit`` events.
    if len(filtered) > limit:
        filtered = filtered[-limit:]

    return {
        "since_seconds": int(window.total_seconds()),
        "count": len(filtered),
        "buffer_maxlen": LOG_BUFFER_MAXLEN,
        "buffer_size": len(snapshot),
        "otel_exporter_attached": is_otel_log_exporter_attached(),
        "events": filtered,
    }


@router.get("/logs/buffer-stats", summary="Ring buffer + OTel exporter stats")
def admin_get_buffer_stats(
    _admin: Principal = Depends(require_admin),
) -> dict[str, Any]:
    """Tiny diagnostic — surfaces the buffer size + OTel attach flag.

    The endpoint never raises: if the buffer module is missing, the
    response carries ``buffer_maxlen=0`` and the SPA renders an
    "Logging module not loaded" banner.
    """
    buffer = get_log_buffer()
    return {
        "buffer_maxlen": LOG_BUFFER_MAXLEN,
        "buffer_size": len(buffer),
        "otel_exporter_attached": is_otel_log_exporter_attached(),
    }