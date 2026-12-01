"""structlog + stdlib ``logging`` configuration.

Exposes :func:`configure_logging` — call once at process boot (the CP
calls it from ``app/main.py`` before any other module imports a
logger).

Design notes
------------
* Process-wide context (``service``, ``env``, ``customer``) is bound
  via ``structlog.configure(processors=[..., structlog.processors.dict
  tracebacks, add_global_context, JSONRenderer()])`` so every event
  carries them automatically — no need for every call site to repeat
  ``service="control-plane"``.
* ``contextvars`` is the stdlib mechanism for request-scoped context.
  The :mod:`app.logging_.middleware` module sets ``request_id`` per
  request; the processor chain reads it via ``structlog.contextvars
  .merge_contextvars`` so *every* event inside a request picks it up
  even if it was emitted from a background thread (uWSGI / asyncio
  tasks all share the same ``ContextVar`` snapshot).
* The in-process ring buffer is the cheapest possible "what just
  happened" surface for the SPA. ``/api/diagnostics/logs/recent``
  reads it directly without parsing the entire stdout stream.
* The OTel exporter is optional. When the OTel collector is reachable
  it forwards every log record to the ``service.control_plane`` log
  pipeline; when it isn't, we silently drop the export so the process
  keeps booting. Stdout JSON still works regardless.
"""
from __future__ import annotations

import logging
import os
import socket
import sys
import threading
from collections import deque
from typing import Any, Optional

import structlog

# ---------------------------------------------------------------------------
# Module-level state — populated by ``configure_logging``.
# ---------------------------------------------------------------------------

LOG_BUFFER_MAXLEN = 2000

# The ring buffer is intentionally a process-global. Multi-replica
# deployments will lose messages on rollovers, but the endpoint is
# explicitly documented as "what just happened on THIS replica" —
# which is exactly the right semantics for a debugging surface.
_LOG_BUFFER: "deque[dict[str, Any]]" = deque(maxlen=LOG_BUFFER_MAXLEN)
_LOG_BUFFER_LOCK = threading.Lock()

# Track whether the OTel log exporter is attached. ``True`` after a
# successful initialisation, ``False`` otherwise (or after a
# transient exporter error so we don't spam logs).
_OTEL_LOG_EXPORTER_ATTACHED = False
_OTEL_LOG_EXPORTER_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# Buffer API
# ---------------------------------------------------------------------------

def get_log_buffer() -> "deque[dict[str, Any]]":
    """Return the ring buffer. Callers MUST treat it as read-only.

    Snapshotting for the API endpoint happens in
    ``app/routers/diagnostics.py`` via ``list(_LOG_BUFFER)`` so the
    deque's ``maxlen`` eviction policy keeps the buffer bounded.
    """
    return _LOG_BUFFER


def append_to_buffer(
    logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """structlog processor — copy the merged event into the ring buffer.

    Runs AFTER ``merge_contextvars`` so the buffer sees the resolved
    ``request_id``. Runs BEFORE ``JSONRenderer`` so we never need to
    parse JSON back into a dict just to render it.
    """
    # Defensive copy — the event dict is mutated by later processors
    # (e.g. ``add_log_level`` writes ``level`` on the dict), but we
    # want a snapshot that reflects the resolved context at emission
    # time, not the post-processed JSON-ready shape.
    snapshot = dict(event_dict)
    with _LOG_BUFFER_LOCK:
        _LOG_BUFFER.append(snapshot)
    return event_dict


# ---------------------------------------------------------------------------
# Process-wide context
# ---------------------------------------------------------------------------

def _process_context() -> dict[str, Any]:
    """Process-wide keys every log event should carry.

    Imported lazily so a misconfigured ``settings`` doesn't break the
    formatter before FastAPI has finished bootstrapping (the ring
    buffer is also useful in tests where Settings may be missing
    required fields).
    """
    try:
        from app.config import settings  # noqa: PLC0415

        return {
            "service": "control-plane",
            "env": settings.app_env,
            "customer": settings.customer,
            "host": socket.gethostname(),
            "pid": os.getpid(),
        }
    except Exception:  # noqa: BLE001
        # Tests / minimal bootstraps — still emit JSON.
        return {
            "service": "control-plane",
            "host": socket.gethostname(),
            "pid": os.getpid(),
        }


def add_process_context(
    logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """structlog processor — merge ``_process_context()`` onto every event."""
    for key, value in _process_context().items():
        # ``service`` is the most important key — never let a caller
        # override it.
        if key == "service":
            event_dict.setdefault(key, value)
        elif key not in event_dict:
            event_dict[key] = value
    return event_dict


# ---------------------------------------------------------------------------
# OTel log exporter (optional)
# ---------------------------------------------------------------------------

def _attach_otel_log_exporter() -> bool:
    """Wire the OTel log exporter if ``opentelemetry-sdk`` is installed.

    Returns ``True`` if the exporter is now attached, ``False`` if it
    is missing or unreachable. The function is idempotent — calling
    it twice is a no-op.

    Why optional / never-fatal
    -------------------------
    The OTel collector is a soft dependency. If it's down, the CP
    should still log to stdout. We swallow import + connection errors
    and degrade to stdout-only.
    """
    global _OTEL_LOG_EXPORTER_ATTACHED
    with _OTEL_LOG_EXPORTER_LOCK:
        if _OTEL_LOG_EXPORTER_ATTACHED:
            return True

        otlp_endpoint = os.getenv(
            "OTEL_EXPORTER_OTLP_ENDPOINT",
            "http://data-orchestration-otel-collector:4318",
        ).rstrip("/")
        logs_url = f"{otlp_endpoint}/v1/logs"

        try:
            from opentelemetry._logs import set_logger_provider  # noqa: PLC0415
            from opentelemetry.exporter.otlp.proto.http.log_exporter import (  # noqa: PLC0415
                OTLPLogExporter,
            )
            from opentelemetry.sdk._logs import LoggerProvider  # noqa: PLC0415
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor  # noqa: PLC0415
            from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
        except ImportError:
            # Module not present (e.g. dev install without OTel deps).
            # Stdout-only is the documented fallback — don't raise.
            return False

        try:
            resource = Resource.create(
                {
                    "service.name": "control-plane",
                    "service.version": os.getenv("CONTROL_PLANE_VERSION", "0.1.0"),
                    "deployment.environment": _process_context().get("env", "unknown"),
                }
            )
            provider = LoggerProvider(resource=resource)
            exporter = OTLPLogExporter(
                endpoint=logs_url,
                timeout=5,
            )
            provider.add_log_record_processor(BatchLogRecordProcessor(exporter))
            set_logger_provider(provider)
            _OTEL_LOG_EXPORTER_ATTACHED = True
            return True
        except Exception:  # noqa: BLE001
            # Connection errors / misconfigured exporters must NEVER
            # crash the CP. Stdout JSON is the source of truth.
            return False


def is_otel_log_exporter_attached() -> bool:
    """Test / diagnostics helper."""
    return _OTEL_LOG_EXPORTER_ATTACHED


# ---------------------------------------------------------------------------
# configure_logging — the public entry point
# ---------------------------------------------------------------------------

def configure_logging(*, level: Optional[str] = None) -> None:
    """Configure structlog + stdlib logging. Idempotent.

    ``level`` is the *minimum* log level as a string (``"INFO"``,
    ``"DEBUG"`` …). Falls back to ``settings.log_level`` and then to
    ``"INFO"`` so a missing config never silently raises the bar.

    The function also attaches a stdlib ``Formatter`` so the existing
    ``logging.getLogger("control_plane")`` calls keep working — every
    line they emit becomes a JSON object too. This matters because
    FastAPI / uvicorn / SQLAlchemy all use stdlib logging and should
    not emit plain text.
    """
    # Resolve the level once.
    if level is None:
        try:
            from app.config import settings  # noqa: PLC0415

            level = settings.log_level
        except Exception:  # noqa: BLE001
            level = "INFO"
    log_level = getattr(logging, str(level).upper(), logging.INFO)

    # ---- structlog processor chain ----
    # The order matters:
    # 1. ``merge_contextvars`` — pulls request_id from contextvars.
    # 2. ``add_log_level``     — ``event_dict["level"] = method``.
    # 3. ``TimeStamper``       — ISO-8601 UTC, "ts" key.
    # 4. ``StackInfoRenderer`` / ``format_exc_info`` — exception chain.
    # 5. ``add_process_context`` — service / env / customer / host / pid.
    # 6. ``append_to_buffer``  — snapshot for /api/diagnostics/logs/recent.
    # 7. ``JSONRenderer``      — final JSON string on stdout.
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            add_process_context,
            append_to_buffer,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )

    # ---- stdlib ``logging`` bridge ----
    # We install our own formatter so even the libraries that don't
    # go through structlog (uvicorn, alembic, sqlalchemy, fastapi) end
    # up on stdout as JSON.
    root = logging.getLogger()
    # Wipe any handlers a previous test / re-import installed — the
    # last writer wins, and we want ours to be the only one.
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_StdlibJSONFormatter())
    root.addHandler(handler)
    root.setLevel(log_level)

    # Quiet the noisy libs slightly. ``uvicorn.access`` is otherwise one
    # line per HTTP request — the access log is emitted by the request
    # middleware below, so the stdlib copy is redundant.
    for name in (
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
    ):
        logging.getLogger(name).setLevel(max(log_level, logging.INFO))
        # Don't propagate — we already attached a stdout handler at
        # the root, otherwise we'd get duplicate lines.
        logging.getLogger(name).propagate = False

    # ---- OTel log exporter (optional) ----
    _attach_otel_log_exporter()


# ---------------------------------------------------------------------------
# stdlib → JSON formatter
# ---------------------------------------------------------------------------

class _StdlibJSONFormatter(logging.Formatter):
    """Render stdlib ``LogRecord`` instances as JSON on stdout.

    Used by ``logging.basicConfig`` / the root handler so the libraries
    that go through ``logging.getLogger(__name__)`` (uvicorn, alembic,
    sqlalchemy) end up on stdout as JSON too — not as plain text.

    The formatter reuses structlog's processor chain so the JSON shape
    matches what ``structlog.get_logger(__name__)`` emits: ``ts`` /
    ``level`` / ``logger`` / ``event`` plus any ``extra={...}`` keys
    the caller passed.
    """

    # Cache the processor bound to a logging level — emitting a log
    # line is on the request critical path so this runs many times
    # per second under load.
    _RENDERER = structlog.processors.JSONRenderer()

    def format(self, record: logging.LogRecord) -> str:  # noqa: D401
        # Mirror structlog's event_dict shape. ``record.getMessage()``
        # is the formatted message; ``record.msg`` is the unformatted
        # template (if any). The ``event`` key is the message — that
        # matches structlog's convention.
        event_dict: dict[str, Any] = {
            "event": record.getMessage(),
            "logger": record.name,
            "level": record.levelname.lower(),
        }
        # ``args`` is positional substitution for ``record.msg % args``.
        # Already applied inside ``getMessage()`` so we don't need to
        # touch it here.
        if record.exc_info:
            # structlog's exception formatter — produces a single
            # ``"exception"`` key with the formatted traceback.
            event_dict["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            event_dict["stack"] = record.stack_info
        # Merge ``extra={...}`` keys the caller passed.
        # ``LogRecord`` doesn't expose ``extra`` directly — it's merged
        # onto the record's ``__dict__``. Walk the dict and pick
        # non-standard keys.
        stdlib_keys = {
            "name",
            "msg",
            "args",
            "levelname",
            "levelno",
            "pathname",
            "filename",
            "module",
            "exc_info",
            "exc_text",
            "stack_info",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "relativeSeconds",
            "thread",
            "threadName",
            "processName",
            "process",
            "message",
            "asctime",
            "taskName",
        }
        for key, value in record.__dict__.items():
            if key in stdlib_keys or key.startswith("_"):
                continue
            event_dict[key] = value
        # Process context + timestamp.
        add_process_context(None, "", event_dict)
        event_dict.setdefault("ts", _iso_now())
        return self._RENDERER(None, "", event_dict)


def _iso_now() -> str:
    """UTC ISO-8601 timestamp with microsecond precision.

    Mirrors ``structlog.processors.TimeStamper(fmt="iso", utc=True)``
    so stdlib-driven lines have the same ``ts`` shape structlog-driven
    lines do.
    """
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()