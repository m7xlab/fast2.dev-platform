# fast2dev-airbyte-mcp

Airbyte MCP server (PyAirbyte `airbyte.mcp.server` over streamable HTTP) packaged as a container.
It runs as a pod behind `data-mcp-hub`, which is the only client allowed to reach it.

- Transport: streamable HTTP on port 8080, path `/mcp`, health at `/health`.
- Caller tokens are Keycloak access tokens forwarded by the hub and verified with
  `AIRBYTE_MCP_AUTH_JWKS_URI`, `AIRBYTE_MCP_AUTH_ISSUER` and `AIRBYTE_MCP_AUTH_AUDIENCE`.
- The Airbyte API is selected with `AIRBYTE_CLOUD_API_URL` (the in-cluster public API of the platform Airbyte).

Configuration lives in the hub chart: `platform/charts/data_services_charts/mcp_hub`.

Build: `./build.sh`
