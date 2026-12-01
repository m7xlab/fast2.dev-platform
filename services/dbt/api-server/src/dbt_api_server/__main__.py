"""Entry point: `python -m dbt_api_server` or `dbt-api-server` console script."""

from __future__ import annotations

import os

import uvicorn

from dbt_api_server import __version__
from dbt_api_server.config import get_settings
from dbt_api_server.logging import configure_logging, get_logger


def main() -> None:
    """Boot uvicorn with the configured host/port and worker count."""
    settings = get_settings()
    configure_logging(settings)
    log = get_logger("dbt-api-server")
    log.info("starting", version=__version__, host=settings.host, port=settings.port)

    # `api_workers` defaults to 1. The API is a thin glue layer; running
    # more than one adds nothing because all real work is in the workers.
    # The uvicorn worker class is asyncio, which means each process is
    # single-threaded but can serve many concurrent connections.
    workers = int(os.environ.get("DBT_API_WORKERS", str(settings.api_workers)))
    uvicorn.run(
        "dbt_api_server.api.app:create_app",
        host=settings.host,
        port=settings.port,
        workers=workers,
        log_config=None,  # we configure structlog ourselves
        access_log=False,  # structlog access lines
        timeout_keep_alive=30,
    )


if __name__ == "__main__":
    main()
