"""Airbyte helpers for dbt init.

Dual client:
  * Public API  ``{AIRBYTE_INTERNAL_API_URL}/api/public/v1/...`` — wizard picker
    (port of ``data-platform-ui-core/app/app.py`` get_airbyte_*).
  * Config API  ``{AIRBYTE_INTERNAL_API_URL}/api/v1/...`` — syncCatalog for
    schema generation (port of ``data-platform-init-core/app/airbyte.py`` +
    ``init_setup_files_v2/create_yml_schema.py``).
"""
from __future__ import annotations

import logging
import urllib.parse
from typing import Any, Optional

import httpx
from packaging import version

from app.config import settings

logger = logging.getLogger("control_plane.dbt_init.airbyte")

NONE_CONNECTION_LABEL = "None - Basic dbt Labs Project Initialization"
_LAST_V1_BQ_TAG = version.parse("1.10.2")


def _server_base() -> str:
    """In-cluster airbyte-server base (no trailing slash, no /api suffix)."""
    raw = (settings.airbyte_internal_api_url or "").rstrip("/")
    if not raw:
        return ""
    for suffix in ("/api/public", "/api/v1", "/api"):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)]
            break
    return raw.rstrip("/")


def public_api_base() -> str:
    base = _server_base()
    return f"{base}/api/public/v1" if base else ""


def config_api_base() -> str:
    base = _server_base()
    return f"{base}/api/v1" if base else ""


async def get_workspace_id(client: httpx.AsyncClient | None = None) -> Optional[str]:
    """GET /api/public/v1/workspaces → first workspaceId."""
    base = public_api_base()
    if not base:
        logger.error("AIRBYTE_INTERNAL_API_URL is not set")
        return None

    async def _do(c: httpx.AsyncClient) -> Optional[str]:
        resp = await c.get(f"{base}/workspaces", headers={"accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()
        workspaces = data.get("data", []) if isinstance(data, dict) else data
        if workspaces:
            return workspaces[0].get("workspaceId")
        return None

    try:
        if client is not None:
            return await _do(client)
        async with httpx.AsyncClient(timeout=30.0) as c:
            return await _do(c)
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_workspace_id failed: %s", exc)
        return None


async def _destination_meta(
    client: httpx.AsyncClient,
    destination_id: str,
    workspace_id: str,
) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Return (init_version, destination_definition_name, dwh_type)."""
    pub = public_api_base()
    dest_resp = await client.get(
        f"{pub}/destinations/{destination_id}",
        headers={"accept": "application/json"},
    )
    dest_resp.raise_for_status()
    dest = dest_resp.json()
    definition_id = dest.get("definitionId") or dest.get("destinationDefinitionId") or ""
    if not definition_id:
        return None, dest.get("name"), None

    def_resp = await client.get(
        f"{pub}/workspaces/{workspace_id}/definitions/destinations/{definition_id}",
        headers={"accept": "application/json"},
    )
    def_resp.raise_for_status()
    definition = def_resp.json()
    docker_tag = definition.get("dockerImageTag") or ""
    docker_repo = definition.get("dockerRepository") or ""
    dest_name = definition.get("name") or dest.get("name")

    dwh_type: Optional[str] = None
    if docker_repo == "airbyte/destination-bigquery":
        dwh_type = "bigquery"
    elif docker_repo == "airbyte/destination-snowflake":
        dwh_type = "snowflake"
    elif docker_repo == "airbyte/destination-redshift":
        dwh_type = "redshift"
    elif docker_repo == "airbyte/destination-fabric":
        dwh_type = "fabric"
    elif docker_repo == "airbyte/destination-motherduck":
        dwh_type = "motherduck"

    init_version: Optional[int] = None
    if docker_tag:
        try:
            init_version = 2 if version.parse(docker_tag) > _LAST_V1_BQ_TAG else 1
        except Exception:  # noqa: BLE001
            init_version = 2
    return init_version, dest_name, dwh_type


def _none_option() -> dict[str, dict[str, Any]]:
    return {
        NONE_CONNECTION_LABEL: {
            "connection": "None",
            "destination_version": "None",
            "destination_name": "None",
            "destination_type": "None",
        }
    }


async def list_connections_for_picker() -> dict[str, dict[str, Any]]:
    """Public-API scrape matching the old Flask ``get_airbyte_connections`` shape."""
    result = _none_option()
    base = public_api_base()
    if not base:
        logger.error("AIRBYTE_INTERNAL_API_URL is not set — returning None option only")
        return result

    async with httpx.AsyncClient(timeout=60.0) as client:
        workspace_id = await get_workspace_id(client)
        if not workspace_id:
            return result

        limit = 100
        offset = 0
        has_more = True
        while has_more:
            params = {"limit": limit, "offset": offset}
            url = f"{base}/connections?{urllib.parse.urlencode(params)}"
            try:
                resp = await client.get(url, headers={"accept": "application/json"})
                resp.raise_for_status()
            except Exception as exc:  # noqa: BLE001
                logger.warning("list connections failed at offset=%s: %s", offset, exc)
                break

            payload = resp.json()
            connections = payload.get("data", []) if isinstance(payload, dict) else []
            for connection in connections:
                connection_id = connection.get("connectionId")
                destination_id = connection.get("destinationId")
                name = connection.get("name") or connection_id
                init_version, destination_name, dwh_type = (None, None, None)
                if destination_id:
                    try:
                        init_version, destination_name, dwh_type = await _destination_meta(
                            client, destination_id, workspace_id
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "destination meta failed for %s: %s", destination_id, exc
                        )
                result[name] = {
                    "connection": connection_id,
                    "destination_id": destination_id,
                    "destination_version": init_version if init_version is not None else 2,
                    "destination_name": destination_name,
                    "destination_type": dwh_type,
                    "workspace_id": workspace_id,
                }

            next_url = payload.get("next") if isinstance(payload, dict) else None
            pagination = payload.get("pagination", {}) if isinstance(payload, dict) else {}
            if next_url and isinstance(next_url, str) and "offset" in next_url:
                try:
                    parsed = urllib.parse.urlparse(next_url)
                    query = urllib.parse.parse_qs(parsed.query)
                    offset = int(query.get("offset", [offset + limit])[0])
                except (ValueError, KeyError, IndexError):
                    offset += limit
            elif pagination.get("hasMore"):
                offset += limit
            elif len(connections) < limit:
                has_more = False
            elif len(connections) == limit:
                offset += limit
                if offset > 10_000:
                    has_more = False
            else:
                has_more = False

    return result


async def get_airbyte_destination_version(connection_id: str) -> dict[str, Any]:
    """Config-API lookup of destination docker tag for a connection."""
    cfg = config_api_base()
    if not cfg:
        return {"version": "unknown", "error": "AIRBYTE_INTERNAL_API_URL not set"}

    async with httpx.AsyncClient(timeout=15.0) as client:
        conn_resp = await client.post(
            f"{cfg}/connections/get",
            json={"connectionId": connection_id},
            headers={"Content-Type": "application/json"},
        )
        conn_resp.raise_for_status()
        conn = conn_resp.json()
        destination_id = conn.get("destinationId")
        if not destination_id:
            return {"version": "unknown", "error": "no destinationId"}

        dest_resp = await client.post(
            f"{cfg}/destinations/get",
            json={"destinationId": destination_id},
            headers={"Content-Type": "application/json"},
        )
        dest_resp.raise_for_status()
        dest = dest_resp.json()
        def_resp = await client.post(
            f"{cfg}/destination_definitions/get",
            json={"destinationDefinitionId": dest.get("destinationDefinitionId")},
            headers={"Content-Type": "application/json"},
        )
        def_resp.raise_for_status()
        tag = def_resp.json().get("dockerImageTag", "unknown")
        return {
            "version": tag,
            "destination_id": destination_id,
            "destination_type": dest.get("name"),
            "init_version": 2,  # Fast2.Dev: always v2
        }


async def list_connections_config_api(workspace_id: str) -> dict[str, Any]:
    """POST /api/v1/connections/list — includes syncCatalog for model gen."""
    cfg = config_api_base()
    if not cfg:
        raise RuntimeError("AIRBYTE_INTERNAL_API_URL not set")
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{cfg}/connections/list",
            json={"workspaceId": workspace_id},
            headers={"Content-Type": "application/json"},
        )
        resp.raise_for_status()
        return resp.json()


async def list_destinations_config_api(workspace_id: str) -> dict[str, Any]:
    cfg = config_api_base()
    if not cfg:
        raise RuntimeError("AIRBYTE_INTERNAL_API_URL not set")
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            f"{cfg}/destinations/list",
            json={"workspaceId": workspace_id},
            headers={"Content-Type": "application/json"},
        )
        resp.raise_for_status()
        return resp.json()
