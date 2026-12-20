"""
MCP server configuration.

An `MCPServerConfig` describes one MCP server: how to reach it and which of
its tools are exposed. Projects add remote servers over streamable HTTP; the
runner builds one config per enabled server, with the headers it decrypted
(an Authorization header, an API key).

Exposure is two-layered:
  - `allowed_agents` — which agents may use this server (empty = all),
  - `tool_allowlist` — which of the server's tools are exposed (empty = all).

The stdio and SSE transports stay for local use and tests; hosted projects
only ever get HTTP servers, since a stdio server would run a command on the
runner.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class MCPTransport(StrEnum):
    HTTP = "http"  # streamable HTTP: the current remote transport
    SSE = "sse"  # the older HTTP + SSE transport
    STDIO = "stdio"  # launch a subprocess, talk over stdin/stdout (local only)


class MCPServerConfig(BaseModel):
    """How to reach one MCP server, and which agents/tools it exposes."""

    # Stable id, e.g. "github" / "linear". Must not contain the "__" separator
    # the manager uses to namespace tool names.
    id: str = Field(min_length=1, max_length=64)
    name: str = ""
    description: str = ""
    transport: MCPTransport = MCPTransport.HTTP

    # ── http / sse transports ─────────────────────────────────────────────────
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    # Seconds to wait for an HTTP response (connect, and each request).
    timeout: float = 30.0

    # ── stdio transport ────────────────────────────────────────────────────────
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None

    # ── exposure ───────────────────────────────────────────────────────────────
    enabled: bool = True
    allowed_agents: list[str] = Field(default_factory=list)
    tool_allowlist: list[str] = Field(default_factory=list)

    def allows_agent(self, agent_id: str) -> bool:
        """True if this server is exposed to ``agent_id`` (empty list = all)."""
        return not self.allowed_agents or agent_id in self.allowed_agents

    def allows_tool(self, tool_name: str) -> bool:
        """True if ``tool_name`` is exposed by this server (empty list = all)."""
        return not self.tool_allowlist or tool_name in self.tool_allowlist
