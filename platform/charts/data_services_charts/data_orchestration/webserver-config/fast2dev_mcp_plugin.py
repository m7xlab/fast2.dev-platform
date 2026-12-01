"""Fast2.Dev Airflow plugin: accept Keycloak bearers on the Airflow MCP endpoint.

Registers fast2dev_auth.KeycloakMcpBearerMiddleware as a root middleware of the
Airflow API server so the data-mcp-hub can forward the user's Keycloak token.

Version: 1.0.0
"""
from __future__ import annotations

from airflow.plugins_manager import AirflowPlugin

from fast2dev_auth import KeycloakMcpBearerMiddleware


class Fast2DevMcpAuthPlugin(AirflowPlugin):
    name = "fast2dev_mcp_auth"
    fastapi_root_middlewares = [
        {
            "middleware": KeycloakMcpBearerMiddleware,
            "args": [],
            "kwargs": {},
            "name": "Fast2.Dev Keycloak MCP bearer",
        }
    ]
