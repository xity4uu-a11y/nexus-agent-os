"""Universal MCP Hub: stdio/HTTP MCP client, SHA-256 rug-pull detector, and RBAC tool gateway."""

from nexus.mcp_hub.hub import (
    McpHub,
    McpHubError,
    compute_tool_fingerprint,
    lint_tool_definition,
    serialize_mcp_server,
)

__all__ = [
    "McpHub",
    "McpHubError",
    "compute_tool_fingerprint",
    "lint_tool_definition",
    "serialize_mcp_server",
]
