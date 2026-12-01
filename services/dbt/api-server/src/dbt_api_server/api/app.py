"""FastAPI application factory.

Lifespan management:
- on startup: load settings, configure logging, ensure the project is
  cloned and dbt deps installed, load the manifest artifact. The API
  process is *meant* to come up quickly because the parse is decoupled
  into a separate Job; if the artifact is missing, /health/ready fails
  but /health/startup succeeds so K8s doesn't loop the pod.
- on shutdown: nothing to flush (state is in Valkey, manifests are on
  disk, run dirs are reaped by the TTL).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from dbt_api_server import __version__
from dbt_api_server.api import health, legacy, v2
from dbt_api_server.api.deps import _redis_client
from dbt_api_server.config import Settings, get_settings
from dbt_api_server.dbt import manifest as manifest_mod
from dbt_api_server.dbt import project as project_mod
from dbt_api_server.errors import (
    ConfigurationError,
    DbtApiError,
    InvalidCommandError,
    ManifestNotReadyError,
    ProjectError,
    QueueFullError,
    RunNotFoundError,
)
from dbt_api_server.execution.queue import ConcurrencyGate, IdempotencyKey
from dbt_api_server.execution.state import RunState
from dbt_api_server.logging import configure_logging, get_logger

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialise the API process: logging, Redis, project, manifest."""
    settings: Settings = get_settings()
    configure_logging(settings)
    log.info("api-server starting", version=__version__, project=settings.project_name)

    redis_client = _redis_client(settings.valkey_url)
    app.state.settings = settings
    app.state.redis = redis_client
    app.state.run_state = RunState(redis_client, settings)
    app.state.gate = ConcurrencyGate(redis_client, settings)
    app.state.idem = IdempotencyKey(redis_client)

    # Best-effort project prep. The parse Job is the canonical place for
    # this; doing it here is a convenience for local dev. Skip entirely
    # if the project is already on disk (mounted volume, dev fixture, or
    # an out-of-band clone) — the parse Job is the canonical path.
    if not project_mod.project_exists(settings):
        if settings.git_url.get_secret_value():
            try:
                log.info("cloning project on first start")
                await asyncio.to_thread(project_mod.ensure_cloned, settings)
                await asyncio.to_thread(project_mod.run_dbt_deps, settings)
            except ProjectError as exc:
                log.error("project prep failed", error=exc.message)
                # Don't refuse to come up — readiness probe will fail
                # until this is fixed and a refresh is issued.
        else:
            log.warning(
                "project not found and no git URL configured; "
                "deploy the parse Job or set DBT_API_GIT_URL"
            )

    # Load the warm manifest if available. The API doesn't actually run
    # dbt; it just answers /v1/project and the readiness probe. Workers
    # load the manifest themselves.
    if settings.manifest_path.is_file():
        try:
            manifest_mod.STORE.load_artifact(settings.manifest_path)
        except Exception as exc:
            log.error("manifest load failed", error=str(exc))

    log.info("api-server ready", host=settings.host, port=settings.port)
    try:
        yield
    finally:
        log.info("api-server shutting down")
        with suppress(Exception):
            redis_client.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Construct the FastAPI app. Settings are injected for tests."""
    settings = settings or get_settings()
    app = FastAPI(
        title="fast2dev-dbt-api-server",
        version=__version__,
        description="Serve a pre-warmed dbt project as a concurrent HTTP API",
        lifespan=lifespan,
    )

    _install_exception_handlers(app)
    _install_routers(app)
    _install_root_endpoints(app, settings)
    return app


def _install_exception_handlers(app: FastAPI) -> None:
    """Map domain errors to HTTP responses uniformly."""

    @app.exception_handler(DbtApiError)
    async def _domain(request: Request, exc: DbtApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"error": exc.code, "message": exc.message, "context": exc.context},
        )

    @app.exception_handler(RunNotFoundError)
    async def _not_found(request: Request, exc: RunNotFoundError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": exc.code, "message": exc.message},
        )

    @app.exception_handler(InvalidCommandError)
    async def _bad_command(request: Request, exc: InvalidCommandError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": exc.code, "message": exc.message, "context": exc.context},
        )

    @app.exception_handler(QueueFullError)
    async def _queue_full(request: Request, exc: QueueFullError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"error": exc.code, "message": exc.message, "context": exc.context},
            headers={"Retry-After": "10"},
        )

    @app.exception_handler(ManifestNotReadyError)
    async def _no_manifest(request: Request, exc: ManifestNotReadyError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"error": exc.code, "message": exc.message},
        )

    @app.exception_handler(ProjectError)
    async def _project(request: Request, exc: ProjectError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": exc.code, "message": exc.message, "context": exc.context},
        )

    @app.exception_handler(ConfigurationError)
    async def _config(request: Request, exc: ConfigurationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": exc.code, "message": exc.message},
        )


def _install_routers(app: FastAPI) -> None:
    """Mount all the route modules."""
    app.include_router(health.router, tags=["health"])
    app.include_router(v2.router, tags=["v2"])
    app.include_router(legacy.router, tags=["legacy"])


def _install_root_endpoints(app: FastAPI, settings: Settings) -> None:
    """Unversioned convenience endpoints used by the old operator and K8s."""

    @app.post("/ready", include_in_schema=False)
    async def ready_post() -> dict[str, str]:
        """POST /ready retained for the old chart's liveness probe."""
        return {"status": "ok"}

    @app.get("/ready", include_in_schema=False)
    async def ready_get() -> dict[str, str]:
        """GET form for the new chart's readinessProbe."""
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, Any]:
        return {
            "service": "fast2dev-dbt-api-server",
            "version": __version__,
            "project": settings.project_name,
            "docs": "/docs",
        }
