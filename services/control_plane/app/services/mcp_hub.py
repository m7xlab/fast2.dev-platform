"""Status of the data-mcp-hub for the signed-in user.

The hub federates the platform MCP servers behind one Keycloak-protected
endpoint. This module asks the hub, with the caller's own access token, which
services answer for that user, and builds the connect instructions shown in the
profile "MCP Hub" tab. Tokens are used for the single status call only; they are
never cached or logged.
"""
from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import settings

logger = logging.getLogger("control_plane.mcp_hub")

HUB_NAME = "data-mcp-hub"
PROTOCOL_VERSION = "2025-06-18"
STATUS_TTL_SECONDS = 60
HUB_TIMEOUT_SECONDS = 12.0

ADMIN_ROLES = {"admin", "consoleadmin"}
USER_ROLES = ADMIN_ROLES | {"user"}

SERVICES: dict[str, dict[str, str]] = {
    "controlplane": {
        "label": "Control plane",
        "description": "Create and manage dbt projects, read data quality reports and search the data catalog.",
    },
    "superset": {
        "label": "Superset",
        "description": "Explore dashboards, charts and datasets, and build new ones.",
    },
    "airflow": {
        "label": "Airflow",
        "description": "Inspect DAGs, runs and task logs, and trigger pipelines.",
    },
    "datahub": {
        "label": "DataHub",
        "description": "Search datasets, follow lineage and manage tags, terms and owners.",
    },
    "grafana": {
        "label": "Grafana",
        "description": "Query metrics and logs, and open dashboards and alerts.",
    },
    "airbyte": {
        "label": "Airbyte",
        "description": "Set up sources, destinations and connections, and run or check syncs.",
        "required_role": "User",
    },
    "argo": {
        "label": "Argo Workflows",
        "description": "See CI/CD pipeline runs and logs, and submit or retry workflows.",
        "required_role": "User",
    },
    "kubernetes": {
        "label": "Kubernetes",
        "description": "Read-only view of pods, logs and events in the platform cluster.",
        "required_role": "Admin",
    },
}

GIT_PROVIDERS: list[dict[str, str]] = [
    {"key": "github", "label": "GitHub"},
    {"key": "gitlab", "label": "GitLab"},
    {"key": "gitea", "label": "Gitea"},
    {"key": "bitbucket", "label": "Bitbucket"},
]

_status_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def hub_enabled() -> bool:
    return bool(settings.mcp_hub_url.strip())


def expected_services() -> list[str]:
    return [s.strip() for s in settings.mcp_hub_services.split(",") if s.strip()]


def token_audiences(token: str) -> list[str]:
    """Audiences of an already-verified access token (payload read only)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        aud = json.loads(base64.urlsafe_b64decode(payload)).get("aud")
    except (IndexError, ValueError, TypeError):
        return []
    if isinstance(aud, str):
        return [aud]
    return [a for a in (aud or []) if isinstance(a, str)]


def _has_role(realm_roles: list[str], accepted: set[str]) -> bool:
    return any((r or "").strip().lower() in accepted for r in realm_roles)


def _parse_body(text: str) -> dict[str, Any]:
    data = text
    for line in text.splitlines():
        if line.startswith("data:"):
            data = line[5:].strip()
    try:
        parsed = json.loads(data)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def _hub_tool_names(token: str) -> list[str]:
    """Tool names the hub returns for this token. Raises ``httpx.HTTPError`` on failure."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
    }
    url = settings.mcp_hub_internal_url
    async with httpx.AsyncClient(timeout=HUB_TIMEOUT_SECONDS) as client:
        init = await client.post(url, headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "fast2dev-control-plane", "version": "1"},
            },
        })
        init.raise_for_status()
        session_id = init.headers.get("Mcp-Session-Id")
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        await client.post(url, headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        listing = await client.post(url, headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        listing.raise_for_status()
        tools = (_parse_body(listing.text).get("result") or {}).get("tools") or []
        return [t.get("name", "") for t in tools if isinstance(t, dict)]


def _service_rows(tool_names: list[str] | None, realm_roles: list[str]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for name in tool_names or []:
        counts[name.split("_", 1)[0]] = counts.get(name.split("_", 1)[0], 0) + 1
    rows = []
    for key in expected_services():
        meta = SERVICES.get(key, {"label": key, "description": ""})
        tools = counts.get(key, 0)
        required = meta.get("required_role")
        if tool_names is None:
            state, reason = "unknown", ""
        elif tools:
            state, reason = "ready", ""
        elif required == "Admin" and not _has_role(realm_roles, ADMIN_ROLES):
            state, reason = "denied", "Needs the Admin role."
        elif required == "User" and not _has_role(realm_roles, USER_ROLES):
            state, reason = "denied", "Needs the User role."
        else:
            state, reason = "unavailable", "Not available: the service is not deployed or is not answering."
        rows.append({
            "key": key,
            "label": meta["label"],
            "description": meta["description"],
            "state": state,
            "reason": reason,
            "tools": tools,
            "identity": "shared" if required else "personal",
        })
    return rows


def connect_clients(hub_url: str) -> list[dict[str, Any]]:
    antigravity = json.dumps({"mcpServers": {HUB_NAME: {"serverUrl": hub_url}}}, indent=2)
    return [
        {
            "key": "claude",
            "label": "Claude Code",
            "steps": [
                {"title": "Run in a terminal", "code": f"claude mcp add --transport http {HUB_NAME} {hub_url}"},
                {"title": "Start claude, type /mcp, choose the hub and authenticate. A browser tab opens for the platform sign-in.", "code": ""},
            ],
        },
        {
            "key": "codex",
            "label": "Codex",
            "steps": [
                {"title": "Add the hub", "code": f"codex mcp add {HUB_NAME} --url {hub_url}"},
                {"title": "Sign in (opens the platform sign-in in your browser)", "code": f"codex mcp login {HUB_NAME}"},
            ],
        },
        {
            "key": "antigravity",
            "label": "Antigravity",
            "steps": [
                {"title": "Add this to ~/.gemini/config/mcp_config.json", "code": antigravity},
                {"title": "Start agy, type /mcp and sign in to the hub when asked.", "code": ""},
            ],
        },
        {
            "key": "other",
            "label": "Other client",
            "steps": [
                {"title": "Add a remote (streamable HTTP) MCP server with this address. Sign-in is OAuth through the platform login.", "code": hub_url},
            ],
        },
    ]


def git_providers(configured: str | None, repo_url: str | None) -> dict[str, Any]:
    configured = (configured or "").strip().lower()
    if configured == "fast2dev":
        configured = "gitlab"
    host = urlparse(repo_url or "").hostname or ""
    endpoints = {
        "github": "https://api.githubcopilot.com/mcp/",
        "gitlab": f"https://{host or 'gitlab.com'}/api/v4/mcp",
        "bitbucket": "https://mcp.atlassian.com/v1/mcp",
    }
    items = []
    for provider in GIT_PROVIDERS:
        key = provider["key"]
        used = key == configured
        url = endpoints.get(key, "")
        self_hosted_github = key == "github" and used and host not in ("", "github.com")
        self_hosted_bitbucket = key == "bitbucket" and used and host not in ("", "bitbucket.org")
        item: dict[str, Any] = {"key": key, "label": provider["label"], "used": used, "url": "", "command": "", "note": ""}
        if not used:
            item["note"] = "Not used by this platform."
        elif key == "gitea":
            item["note"] = "Coming soon: Gitea needs the gitea-mcp program on your machine."
        elif self_hosted_github or self_hosted_bitbucket:
            item["note"] = "This platform uses a self-hosted server, which has no hosted MCP endpoint yet."
        else:
            item["url"] = url
            item["command"] = f"claude mcp add --transport http {key} {url}"
        items.append(item)
    return {"configured": configured or None, "providers": items}


async def hub_status(token: str, sub: str, realm_roles: list[str], refresh: bool = False) -> dict[str, Any]:
    """Overall hub state plus one row per service for this user."""
    if not hub_enabled():
        return {"state": "disabled", "message": "The MCP hub is not deployed on this platform.", "services": []}

    if settings.mcp_hub_audience not in token_audiences(token):
        return {
            "state": "reauth_required",
            "message": "Sign out and sign in again to activate the MCP hub for your account.",
            "services": _service_rows(None, realm_roles),
        }

    now = time.monotonic()
    cached = _status_cache.get(sub)
    if cached and not refresh and now - cached[0] < STATUS_TTL_SECONDS:
        return cached[1]

    try:
        names = await _hub_tool_names(token)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        logger.warning("mcp hub status check failed with HTTP %s", code)
        message = (
            "The hub did not accept your sign-in. Sign out and sign in again."
            if code in (401, 403)
            else f"The hub answered with an error (HTTP {code})."
        )
        return {"state": "error", "message": message, "services": _service_rows(None, realm_roles)}
    except httpx.HTTPError as exc:
        logger.warning("mcp hub unreachable: %s", type(exc).__name__)
        return {
            "state": "error",
            "message": "The hub is not reachable right now. Try again in a minute.",
            "services": _service_rows(None, realm_roles),
        }

    rows = _service_rows(names, realm_roles)
    ready = sum(1 for r in rows if r["state"] == "ready")
    result = {
        "state": "ready" if ready else "error",
        "message": (
            f"{ready} of {len(rows)} services are ready for you."
            if ready
            else "The hub is up, but no service answered for your account."
        ),
        "services": rows,
        "checked_at": int(time.time()),
    }
    _status_cache[sub] = (now, result)
    if len(_status_cache) > 2000:
        for key, _ in sorted(_status_cache.items(), key=lambda kv: kv[1][0])[:500]:
            _status_cache.pop(key, None)
    return result


def reset_cache_for_tests() -> None:
    _status_cache.clear()
