"""
agentharness-mcp: MCP manager.

Projects add remote MCP servers (streamable HTTP) in their settings; the runner
connects them at the start of a run and offers their tools to the agent.

Pieces:
  - `MCPServerConfig`                    — how to reach a server, what it exposes.
  - `connect_server` / `MCPConnection`   — one live MCP session (http / sse / stdio).
  - `MCPManager`                         — lifecycle, capability discovery, and
                                           per-agent tool exposure + dispatch.
"""

from __future__ import annotations

from mcp_manager.config import MCPServerConfig, MCPTransport
from mcp_manager.connection import (
    MCPConnection,
    MCPToolError,
    MCPToolInfo,
    connect_server,
)
from mcp_manager.manager import Connector, ExposedTool, MCPManager, ServerStatus
from mcp_manager.tools import NAME_SEP, exposed_name, to_openai_tool

__all__ = [
    "NAME_SEP",
    "Connector",
    "ExposedTool",
    "MCPConnection",
    "MCPManager",
    "MCPServerConfig",
    "MCPToolError",
    "MCPToolInfo",
    "MCPTransport",
    "ServerStatus",
    "connect_server",
    "exposed_name",
    "to_openai_tool",
]
