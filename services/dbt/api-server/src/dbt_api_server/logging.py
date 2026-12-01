"""Structured logging with run_id correlation."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

import structlog

from dbt_api_server.config import LogFormat, Settings

# Loggers that install their own handlers and would otherwise double-print.
_HIJACKED = ("uvicorn", "uvicorn.error", "uvicorn.access", "celery", "celery.app.trace")


def configure_logging(settings: Settings) -> None:
    """Route stdlib logging through structlog and render once, consistently."""
    level = getattr(logging, settings.log_level, logging.INFO)

    shared: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    renderer: structlog.typing.Processor = (
        structlog.processors.JSONRenderer()
        if settings.log_format is LogFormat.JSON
        else structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty())
    )

    # Hand off to ProcessorFormatter rather than rendering here, so structlog
    # records and stdlib records (dbt, celery, uvicorn) share one render path.
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                renderer,
            ],
        )
    )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)

    for name in _HIJACKED:
        lg = logging.getLogger(name)
        lg.handlers = []
        lg.propagate = True

    # dbt's own logging is configured per-invocation by dbt-core; it writes to
    # the per-run log file, so we deliberately leave it alone here.


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger."""
    return cast("structlog.stdlib.BoundLogger", structlog.get_logger(name))


@contextmanager
def bind_run(run_id: str, **extra: Any) -> Iterator[None]:
    """Attach run_id to every log line emitted inside this block."""
    tokens = structlog.contextvars.bind_contextvars(run_id=run_id, **extra)
    try:
        yield
    finally:
        structlog.contextvars.reset_contextvars(**tokens)
