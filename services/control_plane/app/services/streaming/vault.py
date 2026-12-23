"""Source-database credentials in Vault (KV v2) under ``data-streaming/connections/<name>``.

The control plane logs in with its Kubernetes service-account token against the
``control-plane-streaming`` role, which only grants this subtree.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx

from app.config import settings
from app.services.shared.paths import safe_name

_TOKEN_FILE = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_token: tuple[str, float] | None = None


class VaultError(RuntimeError):
    pass


def _base() -> str:
    return (settings.vault_upstream_url or "").rstrip("/")


def _path(kind: str, name: str) -> str:
    return f"/v1/{settings.streaming_vault_mount}/{kind}/{settings.streaming_vault_prefix}/{safe_name(name)}"


async def _login(client: httpx.AsyncClient) -> str:
    global _token
    if _token and _token[1] > time.monotonic():
        return _token[0]
    try:
        jwt = _TOKEN_FILE.read_text().strip()
    except OSError as exc:
        raise VaultError("no service-account token available for Vault login") from exc
    res = await client.post(
        "/v1/auth/kubernetes/login", json={"role": settings.streaming_vault_role, "jwt": jwt}
    )
    if res.status_code >= 400:
        raise VaultError(f"Vault login failed ({res.status_code}); is the {settings.streaming_vault_role} role configured?")
    auth = res.json()["auth"]
    _token = (auth["client_token"], time.monotonic() + max(int(auth.get("lease_duration", 300)) - 60, 30))
    return _token[0]


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    try:
        async with httpx.AsyncClient(base_url=_base(), timeout=_TIMEOUT) as client:
            token = await _login(client)
            return await client.request(method, path, headers={"X-Vault-Token": token}, **kwargs)
    except httpx.HTTPError as exc:
        raise VaultError(f"Vault unreachable: {type(exc).__name__}") from exc


async def write_connection(name: str, data: dict[str, str]) -> None:
    res = await _call("POST", _path("data", name), json={"data": data})
    if res.status_code >= 400:
        raise VaultError(f"could not store credentials in Vault ({res.status_code})")


async def read_connection(name: str) -> dict[str, str]:
    res = await _call("GET", _path("data", name))
    if res.status_code == 404:
        raise VaultError("credentials for this pipeline are missing in Vault")
    if res.status_code >= 400:
        raise VaultError(f"could not read credentials from Vault ({res.status_code})")
    return res.json()["data"]["data"]


async def delete_connection(name: str) -> None:
    res = await _call("DELETE", _path("metadata", name))
    if res.status_code >= 400 and res.status_code != 404:
        raise VaultError(f"could not remove credentials from Vault ({res.status_code})")
