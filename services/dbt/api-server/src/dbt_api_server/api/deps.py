"""Shared FastAPI dependencies: state, gate, settings, idempotency."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from redis import Redis

from dbt_api_server.config import Settings, get_settings
from dbt_api_server.execution.queue import ConcurrencyGate, IdempotencyKey
from dbt_api_server.execution.state import RunState

# Test-override hook. Production code never touches this; tests
# substitute it with a fakeredis factory. Reset the cache when the
# factory changes so the next call picks up the override.
_redis_factory: Callable[[str], Redis] = Redis.from_url


def set_redis_factory(factory: Callable[[str], Redis] | None) -> None:
    """Replace the Redis client factory (tests only). Pass None to reset."""
    global _redis_factory
    _redis_factory = Redis.from_url if factory is None else factory
    _redis_client.cache_clear()


@lru_cache(maxsize=1)
def _redis_client(valkey_url: str) -> Redis:
    """One Redis client per process.

    `decode_responses=False` everywhere because we store JSON bytes; the
    state layer decodes explicitly. This keeps mixed-type errors loud.
    """
    return _redis_factory(valkey_url, decode_responses=False)  # type: ignore[call-arg]


def get_redis(settings: Annotated[Settings, Depends(get_settings)]) -> Redis:
    """FastAPI dependency: the shared Redis client."""
    return _redis_client(settings.valkey_url)


def get_run_state(
    settings: Annotated[Settings, Depends(get_settings)],
    client: Annotated[Redis, Depends(get_redis)],
) -> RunState:
    """FastAPI dependency: the run state store."""
    return RunState(client, settings)


def get_gate(
    settings: Annotated[Settings, Depends(get_settings)],
    client: Annotated[Redis, Depends(get_redis)],
) -> ConcurrencyGate:
    """FastAPI dependency: the fleet-wide concurrency gate."""
    return ConcurrencyGate(client, settings)


def get_idem(client: Annotated[Redis, Depends(get_redis)]) -> IdempotencyKey:
    """FastAPI dependency: idempotency key helper."""
    return IdempotencyKey(client)
