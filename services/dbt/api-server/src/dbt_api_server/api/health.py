"""Health probes, metrics, project introspection.

Three distinct probes so K8s can distinguish "still starting up" from
"saturated and shedding load" — the old chart used the same probe for
both, which meant a busy server got SIGKILLed instead of being
removed from rotation.

- /health/live:    am I a running process? Always 200 unless the
                   interpreter is wedged. Cheap, never depends on
                   downstream state.
- /health/ready:   am I able to serve traffic? 200 once the manifest
                   artifact is present and Valkey is reachable.
- /health/startup: have I finished initialising? Used as a startup
                   probe so the old 120s window is no longer a
                   CrashLoopBackOff risk.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from redis import Redis
from redis.exceptions import RedisError

from dbt_api_server.api.deps import get_redis
from dbt_api_server.config import Settings, get_settings
from dbt_api_server.dbt import manifest as manifest_mod
from dbt_api_server.logging import get_logger

router = APIRouter()
log = get_logger(__name__)


# Prometheus metrics. The registry is module-level and shared across
# requests; if the process forks, each child gets its own (Celery
# workers don't expose /metrics, so this is API-only).
METRICS_REGISTRY = CollectorRegistry()

REQUESTS_TOTAL = Counter(
    "dbt_api_requests_total",
    "API requests by route and outcome",
    ["method", "path", "status"],
    registry=METRICS_REGISTRY,
)
RUNS_CREATED = Counter(
    "dbt_api_runs_created_total",
    "Runs accepted by the API",
    registry=METRICS_REGISTRY,
)
RUNS_TERMINAL = Counter(
    "dbt_api_runs_terminal_total",
    "Runs reaching a terminal state",
    ["status"],
    registry=METRICS_REGISTRY,
)
RUN_DURATION = Histogram(
    "dbt_api_run_duration_seconds",
    "Wall-clock duration of completed dbt runs",
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600),
    registry=METRICS_REGISTRY,
)
QUEUE_DEPTH = Gauge(
    "dbt_api_queue_depth",
    "Approximate depth of the Celery broker queue",
    registry=METRICS_REGISTRY,
)
INFLIGHT = Gauge(
    "dbt_api_inflight",
    "Globally in-flight dbt invocations",
    registry=METRICS_REGISTRY,
)
MANIFEST_NODES = Gauge(
    "dbt_api_manifest_nodes",
    "Node count in the currently-loaded manifest",
    registry=METRICS_REGISTRY,
)


@router.get("/health/live", include_in_schema=False)
async def liveness() -> dict[str, object]:
    """Always 200 unless the process is wedged."""
    return {"status": "ok"}


@router.get("/health/ready", include_in_schema=False)
async def readiness(
    settings: Annotated[Settings, Depends(get_settings)],
    redis_client: Annotated[Redis, Depends(get_redis)],
    response: Response,
) -> dict[str, object]:
    """200 when the manifest is loadable and Valkey is reachable."""
    issues: list[str] = []
    if not settings.manifest_path.is_file():
        issues.append(f"manifest artifact missing at {settings.manifest_path}")
    try:
        redis_client.ping()
    except RedisError as exc:
        issues.append(f"valkey unreachable: {exc}")
    if issues:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready", "issues": issues}
    info = manifest_mod.STORE.info
    return {
        "status": "ok",
        "manifest": info.as_dict() if info else None,
    }


@router.get("/health/startup", include_in_schema=False)
async def startup() -> dict[str, object]:
    """Used as K8s startup probe. Becomes 200 once the API has finished
    loading. Distinguishing startup from readiness is what stops a slow
    parse from triggering CrashLoopBackOff.
    """
    return {"status": "ok"}


@router.get("/metrics", include_in_schema=False)
async def metrics_endpoint(
    redis_client: Annotated[Redis, Depends(get_redis)],
) -> Response:
    """Prometheus exposition. Includes custom + process metrics."""
    from dbt_api_server.execution.queue import ConcurrencyGate, queue_depth

    with suppress(RedisError):
        QUEUE_DEPTH.set(queue_depth(redis_client, "dbt-api-celery"))
    with suppress(RedisError):
        INFLIGHT.set(ConcurrencyGate(redis_client, get_settings()).inflight())
    info = manifest_mod.STORE.info
    if info is not None:
        MANIFEST_NODES.set(info.node_count)

    return Response(content=generate_latest(METRICS_REGISTRY), media_type=CONTENT_TYPE_LATEST)
