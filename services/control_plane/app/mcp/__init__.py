"""MCP endpoint (``/mcp``) exposing the control plane to the data-mcp-hub."""
from app.mcp.server import McpEndpoint, build_server, mcp_lifespan

__all__ = ["McpEndpoint", "build_server", "mcp_lifespan"]
