"""Structured-logging setup for the control-plane FastAPI process.

Why this exists
---------------
Plain stdlib ``logging`` lines on stdout are hard to query:

  2026-10-06 18:35:40,738 INFO control_plane control-plane booting env=production customer=data

This module:

* Configures ``structlog`` so every emitted line is a single JSON
  object, with the platform context (``service=control-plane``,
  ``env``, ``customer=data``) and the standard processable fields
  (``ts``, ``level``, ``logger``, ``event``).
* Bridges stdlib ``logging`` (used by FastAPI / uvicorn / SQLAlchemy /
  alembic) into the same structlog formatter, so *every* log line on
  stdout — not just the ones we explicitly emit — is JSON.
* Stamps ``request_id`` on every log line emitted inside a request,
  using ``contextvars`` so the request middleware doesn't have to
  thread the value through every call site.
* Appends each emitted event to an in-process ring buffer
  (``collections.deque(maxlen=2000)``) so a UI "what just happened"
  surface (``/api/diagnostics/logs/recent``) doesn't need a Loki
  round-trip.
* Optionally ships the same events to an OTel collector via OTLP/HTTP
  if ``OTEL_EXPORTER_OTLP_ENDPOINT`` is reachable. The exporter never
  crashes the process on a network blip — stdout JSON is the source
  of truth.

Why a sub-package and not a single file
---------------------------------------
The structlog processor chain is ~80 lines, the OTel exporter init is
~50 lines, the ring buffer is ~30 lines, and the request-id middleware
is ~30 lines. Splitting them keeps each concern readable and makes the
unit tests in ``tests/test_logging.py`` touchable.
"""
from __future__ import annotations

from app.logging_.config import (  # noqa: F401
    LOG_BUFFER_MAXLEN,
    configure_logging,
    get_log_buffer,
)
from app.logging_.middleware import (  # noqa: F401
    AccessLogMiddleware,
    RequestIDMiddleware,
)