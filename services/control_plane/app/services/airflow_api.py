"""Airflow 3 REST API v2 client (JWT from /auth/token, cached until expiry)."""
from __future__ import annotations

import time
from typing import Any, Optional

import httpx

from app.config import settings

_TOKEN: dict[str, Any] = {"value": None, "expires": 0.0}
_TOKEN_TTL_SECONDS = 600


class AirflowNotConfigured(RuntimeError):
    pass


def api_base() -> str:
    return (settings.data_orchestrator_api_url or "").strip().rstrip("/")


def _credentials() -> Optional[tuple[str, str]]:
    user = settings.data_orchestrator_base_user
    secret = settings.data_orchestrator_base_user_password
    password = secret.get_secret_value() if secret else None
    return (user, password) if user and password else None


async def _token(client: httpx.AsyncClient, base: str, *, refresh: bool = False) -> str:
    if not refresh and _TOKEN["value"] and _TOKEN["expires"] > time.monotonic():
        return _TOKEN["value"]
    creds = _credentials()
    if not creds:
        raise AirflowNotConfigured("DATA_ORCHESTRATOR_BASE_USER / _PASSWORD not set")
    resp = await client.post(f"{base}/auth/token", json={"username": creds[0], "password": creds[1]})
    resp.raise_for_status()
    _TOKEN["value"] = resp.json()["access_token"]
    _TOKEN["expires"] = time.monotonic() + _TOKEN_TTL_SECONDS
    return _TOKEN["value"]


async def request(method: str, path: str, *, timeout: float = 30.0, **kwargs: Any) -> Any:
    """Call /api/v2{path}; retries once with a fresh token on 401."""
    base = api_base()
    if not base:
        raise AirflowNotConfigured("DATA_ORCHESTRATOR_API_URL is not set")
    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in (0, 1):
            token = await _token(client, base, refresh=attempt == 1)
            resp = await client.request(method, f"{base}/api/v2{path}",
                                        headers={"Authorization": f"Bearer {token}"}, **kwargs)
            if resp.status_code == 401 and attempt == 0:
                continue
            resp.raise_for_status()
            return resp.json() if resp.content else {}
    return {}


async def list_all(path: str, key: str, *, params: Optional[dict] = None,
                   page_size: int = 100, timeout: float = 15.0) -> list[dict]:
    """Every item of a list endpoint, read with offset paging up to ``total_entries``.

    Raises when the listing is cut short, so a caller never acts on a partial list.
    """
    items: list[dict] = []
    while True:
        data = await request("GET", path, timeout=timeout,
                             params={**(params or {}), "limit": page_size, "offset": len(items)})
        page = data.get(key) or []
        total_entries = int(data.get("total_entries") or 0)
        items.extend(page)
        if len(items) >= total_entries:
            break
        if not page:
            raise RuntimeError(f"{path}: empty page at offset {len(items)} of {total_entries}")
    if len(items) != total_entries:
        raise RuntimeError(f"{path}: read {len(items)} items, total_entries is {total_entries}")
    return items


async def cursor_page(path: str, key: str, *, params: dict, cursor: str,
                      page_size: int = 100, timeout: float = 15.0) -> tuple[list[dict], Optional[str]]:
    """One page of a cursor-paged list endpoint: the items and the cursor of the next page.

    ``cursor`` is an empty string for the first page; the returned cursor is None after the last.
    """
    data = await request("GET", path, timeout=timeout, params={**params, "limit": page_size, "cursor": cursor})
    items = data.get(key) or []
    next_cursor = data.get("next_cursor")
    if not items and next_cursor is not None:
        raise RuntimeError(f"{path}: empty page with a next cursor")
    return items, next_cursor


async def total(path: str, *, params: dict, timeout: float = 15.0) -> int:
    """Exact number of items a list endpoint holds for ``params`` (offset mode)."""
    data = await request("GET", path, timeout=timeout, params={**params, "limit": 1})
    return int(data.get("total_entries") or 0)
