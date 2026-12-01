"""Starts the PyAirbyte MCP server over streamable HTTP for the platform Airbyte.

The platform Airbyte API runs without its own authentication (SSO is enforced at the
public host), so the server talks to it with an unsigned placeholder token unless
client credentials are supplied. Callers are authenticated by the MCP transport, which
verifies the Keycloak tokens forwarded by data-mcp-hub (AIRBYTE_MCP_AUTH_* settings).

Organization-level tools call Airbyte Cloud endpoints that a self-hosted Airbyte does not
have, so they are removed before the server starts.
"""
import base64
import json
import os
import sys
import urllib.request


CLOUD_ONLY_TOOLS = (
    "list_cloud_workspaces",
    "list_cloud_organizations",
    "describe_cloud_organization",
    "get_cloud_organization_billing_status",
)


def _segment(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def _log(message: str) -> None:
    print(f"airbyte_mcp: {message}", file=sys.stderr, flush=True)


def _default_workspace(api_url: str, token: str) -> str:
    request = urllib.request.Request(
        f"{api_url}/workspaces?limit=1",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response).get("data") or []
    except Exception as error:  # noqa: BLE001
        _log(f"default workspace lookup failed: {type(error).__name__}")
        return ""
    return data[0].get("workspaceId", "") if data else ""


def main() -> None:
    api_url = os.environ.get("AIRBYTE_CLOUD_API_URL", "").rstrip("/")
    if not api_url:
        sys.exit("airbyte_mcp: AIRBYTE_CLOUD_API_URL is not set")
    os.environ["AIRBYTE_CLOUD_API_URL"] = api_url

    has_client = os.environ.get("AIRBYTE_CLOUD_CLIENT_ID") and os.environ.get("AIRBYTE_CLOUD_CLIENT_SECRET")
    if has_client:
        os.environ.pop("AIRBYTE_CLOUD_BEARER_TOKEN", None)
    elif not os.environ.get("AIRBYTE_CLOUD_BEARER_TOKEN"):
        header = _segment({"alg": "none", "typ": "JWT"})
        payload = _segment({"sub": "data-mcp-hub", "exp": 4102444800})
        os.environ["AIRBYTE_CLOUD_BEARER_TOKEN"] = f"{header}.{payload}."

    if not os.environ.get("AIRBYTE_CLOUD_WORKSPACE_ID") and os.environ.get("AIRBYTE_CLOUD_BEARER_TOKEN"):
        workspace_id = _default_workspace(api_url, os.environ["AIRBYTE_CLOUD_BEARER_TOKEN"])
        if workspace_id:
            os.environ["AIRBYTE_CLOUD_WORKSPACE_ID"] = workspace_id
        else:
            os.environ.pop("AIRBYTE_CLOUD_WORKSPACE_ID", None)
            _log("no default workspace resolved; workspace tools need an explicit workspace_id")

    safe_mode = os.environ.setdefault("AIRBYTE_CLOUD_MCP_SAFE_MODE", "1")
    os.environ.setdefault("AIRBYTE_CLOUD_MCP_LOCAL_DEMO_MODE", safe_mode)

    from airbyte.mcp.server import app

    for name in CLOUD_ONLY_TOOLS:
        try:
            app.local_provider.remove_tool(name)
        except KeyError:
            _log(f"tool {name} is not registered; nothing to hide")

    port = int(os.environ.get("AIRBYTE_MCP_HTTP_PORT", "8080"))
    _log(f"serving streamable HTTP on 0.0.0.0:{port}/mcp")
    app.run(transport="http", host="0.0.0.0", port=port, path="/mcp")


if __name__ == "__main__":
    main()
