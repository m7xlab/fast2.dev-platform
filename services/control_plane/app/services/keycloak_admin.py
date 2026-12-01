"""Keycloak Admin API helpers (group listing for the admin iframe-site form).

Called by: ``app/routers/admin.py`` → ``GET /api/admin/keycloak/groups``
(consumed by ``frontend/src/routes/Admin.tsx`` group multi-select).

No existing ``keycloak_admin`` module (only OIDC verify in
``app/security/keycloak.py``). Does not persist data; returns live path
strings such as ``Access Management/Users``.

User instruction (verbatim excerpt): "If groups are a stale seeded list,
add a backend sync that reads Keycloak groups (including nested paths
like Access Management/Users and Access Management/Viewers) via the
Keycloak Admin API and exposes them to the admin form."

Auth (first match wins):

1. ``KEYCLOAK_ADMIN_USER`` + ``KEYCLOAK_ADMIN_PASSWORD`` — password grant
   against the ``master`` realm ``admin-cli`` client (same pattern the
   lakehouse Keycloak sync jobs use).
2. ``KEYCLOAK_CLIENT_ID`` + ``KEYCLOAK_CLIENT_SECRET`` — client_credentials
   against the configured realm (only works when that confidential
   client has a service account with ``view-realm`` / ``query-groups``).

Base URL resolution:

* ``KEYCLOAK_URL`` if set (host only, e.g. ``https://login.data.fast2.dev``)
* else derived from ``KEYCLOAK_ISSUER`` by stripping ``/realms/<realm>``

When credentials are missing or the Admin API call fails, callers should
fall back to a static allow-list so the admin form still works offline.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from app.config import settings

logger = logging.getLogger("control_plane.keycloak_admin")

# Static fallback used when the Admin API is unreachable. Includes the
# Access Management leaf groups the previous hardcoded SPA list missed.
FALLBACK_GROUP_PATHS: list[str] = [
    "Data Platform Services/Data_Analysis",
    "Data Platform Services/Data_Catalog",
    "Data Platform Services/Data_Governance",
    "Data Platform Services/Data_Manipulation",
    "Data Platform Services/Data_Orchestration",
    "Data Platform Services/Data_Platform",
    "Data Platform Services/Data_Platform_Stats",
    "Data Platform Services/Data_Project_Initialization",
    "Data Platform Services/Data_Project_Management",
    "Data Platform Services/Data_Quality",
    "Data Platform Services/Data_Replication",
    "Data Platform Services/Platform_Monitoring",
    "Access Management/Administrators",
    "Access Management/Users",
    "Access Management/Viewers",
]


def keycloak_base_url() -> str:
    """Return the Keycloak host (no ``/realms/...`` suffix)."""
    explicit = (settings.keycloak_url or "").rstrip("/")
    if explicit:
        return explicit
    issuer = (settings.keycloak_issuer or "").rstrip("/")
    marker = "/realms/"
    if marker in issuer:
        return issuer.split(marker, 1)[0]
    return issuer


def _normalise_path(path: str) -> str:
    return path.strip().lstrip("/")


def _flatten_groups(nodes: list[dict[str, Any]], out: list[str]) -> None:
    for node in nodes:
        path = node.get("path") or ""
        name = node.get("name") or ""
        if path:
            out.append(_normalise_path(str(path)))
        elif name:
            out.append(_normalise_path(str(name)))
        children = node.get("subGroups") or []
        if isinstance(children, list) and children:
            _flatten_groups(children, out)


async def _token_password_grant() -> Optional[str]:
    user = (settings.keycloak_admin_user or "").strip()
    secret = settings.keycloak_admin_password
    if not user or secret is None:
        return None
    password = secret.get_secret_value()
    if not password:
        return None
    base = keycloak_base_url()
    token_url = f"{base}/realms/master/protocol/openid-connect/token"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                token_url,
                data={
                    "grant_type": "password",
                    "client_id": "admin-cli",
                    "username": user,
                    "password": password,
                },
            )
        if r.status_code != 200:
            logger.warning(
                "keycloak admin password grant failed: status=%s", r.status_code
            )
            return None
        return str(r.json().get("access_token") or "") or None
    except Exception as exc:  # noqa: BLE001 — network/TLS; fall back
        logger.warning("keycloak admin password grant error: %s", exc)
        return None


async def _token_client_credentials() -> Optional[str]:
    client_id = (settings.keycloak_client_id or "").strip()
    secret = settings.keycloak_client_secret
    if not client_id or secret is None:
        return None
    client_secret = secret.get_secret_value()
    if not client_secret:
        return None
    issuer = (settings.keycloak_issuer or "").rstrip("/")
    if not issuer:
        return None
    token_url = f"{issuer}/protocol/openid-connect/token"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(
                token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
        if r.status_code != 200:
            logger.info(
                "keycloak client_credentials grant unavailable: status=%s",
                r.status_code,
            )
            return None
        return str(r.json().get("access_token") or "") or None
    except Exception as exc:  # noqa: BLE001
        logger.info("keycloak client_credentials error: %s", exc)
        return None


async def _fetch_admin_token() -> Optional[str]:
    token = await _token_password_grant()
    if token:
        return token
    return await _token_client_credentials()


async def _collect_group_tree(
    client: httpx.AsyncClient,
    base: str,
    realm: str,
    token: str,
    nodes: list[dict[str, Any]],
    out: list[str],
    depth: int = 0,
) -> None:
    """Flatten a Keycloak group tree, fetching children when needed.

    Recent Keycloak versions often return top-level groups with empty
    ``subGroups`` even when ``subGroupCount > 0``. Walk ``/children``
    so nested paths like ``Access Management/Users`` appear.
    """
    if depth > 8:
        return
    headers = {"Authorization": f"Bearer {token}"}
    for node in nodes:
        path = node.get("path") or ""
        name = node.get("name") or ""
        if path:
            out.append(_normalise_path(str(path)))
        elif name:
            out.append(_normalise_path(str(name)))
        children = node.get("subGroups") or []
        if isinstance(children, list) and children:
            await _collect_group_tree(
                client, base, realm, token, children, out, depth + 1
            )
            continue
        gid = node.get("id")
        sub_count = int(node.get("subGroupCount") or 0)
        if not gid or sub_count <= 0:
            continue
        r = await client.get(
            f"{base}/admin/realms/{realm}/groups/{gid}/children",
            params={"briefRepresentation": "false", "max": 1000},
            headers=headers,
        )
        if r.status_code != 200:
            logger.warning(
                "keycloak group children failed id=%s status=%s",
                gid,
                r.status_code,
            )
            continue
        kids = r.json()
        if isinstance(kids, list) and kids:
            await _collect_group_tree(
                client, base, realm, token, kids, out, depth + 1
            )


async def list_realm_group_paths() -> tuple[list[str], str]:
    """Return ``(paths, source)`` where source is ``keycloak`` or ``fallback``.

    Nested groups are flattened to slash paths without a leading slash
    (e.g. ``Access Management/Users``).
    """
    token = await _fetch_admin_token()
    if not token:
        logger.info("keycloak groups: no admin credentials; using fallback list")
        return list(FALLBACK_GROUP_PATHS), "fallback"

    base = keycloak_base_url()
    realm = settings.keycloak_realm or "data"
    url = f"{base}/admin/realms/{realm}/groups"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.get(
                url,
                params={"briefRepresentation": "false", "max": 1000},
                headers={"Authorization": f"Bearer {token}"},
            )
            if r.status_code != 200:
                logger.warning(
                    "keycloak groups list failed: status=%s body=%s",
                    r.status_code,
                    r.text[:200],
                )
                return list(FALLBACK_GROUP_PATHS), "fallback"
            payload = r.json()
            if not isinstance(payload, list):
                return list(FALLBACK_GROUP_PATHS), "fallback"
            paths: list[str] = []
            await _collect_group_tree(client, base, realm, token, payload, paths)
        unique = sorted({p for p in paths if p})
        if not unique:
            return list(FALLBACK_GROUP_PATHS), "fallback"
        return unique, "keycloak"
    except Exception as exc:  # noqa: BLE001
        logger.warning("keycloak groups list error: %s", exc)
        return list(FALLBACK_GROUP_PATHS), "fallback"
