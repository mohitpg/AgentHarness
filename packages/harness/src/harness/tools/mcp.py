"""
Tools from a project's remote MCP servers.

The runner connects the project's enabled servers at the start of a run
(`connect_mcp`), and every tool they expose becomes a harness tool named
``<server>__<tool>``. A tool the server marks `readOnlyHint` is a read tool;
anything else acts outside the sandbox, so it asks before running in auto
mode. Project permission rules match these names too (``github__*``).

Connecting is best-effort: a server that is down, refuses the credentials or
points at a private address contributes no tools, and its error is reported
in the session's `mcp.status` event.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from mcp_manager import ExposedTool, MCPManager, MCPServerConfig, MCPToolError, connect_server

from harness.netguard import check_url
from harness.tools.base import Tool, ToolContext, ToolResult, clip

MAX_NAME = 64  # what OpenAI-style function names allow
MAX_DESCRIPTION = 2_000
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


class MCPTool(Tool):
    def __init__(self, exposed: ExposedTool, manager: MCPManager, name: str) -> None:
        self.name = name
        self.server = exposed.server_id
        self.target = exposed.exposed_name  # what the manager routes on
        description = exposed.tool.description or exposed.tool.name
        self.description = f"[MCP server {self.server}] {description}"[:MAX_DESCRIPTION]
        schema = exposed.tool.input_schema
        if not isinstance(schema, dict) or schema.get("type") != "object":
            schema = {"type": "object", "properties": {}}
        self.parameters = schema
        self.read_only = exposed.tool.read_only
        self.risk_level = "read" if self.read_only else "external"
        self._manager = manager

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            output = await self._manager.call(self.target, args)
        except MCPToolError as exc:
            return ToolResult(str(exc), True)
        except KeyError:
            return ToolResult(f"MCP server {self.server} is no longer connected.", True)
        return ToolResult(clip(output) or "(no output)")


def mcp_tools(manager: MCPManager, taken: set[str] | None = None) -> list[MCPTool]:
    """One harness tool per exposed MCP tool, with names safe for the model API
    and distinct from each other and from ``taken`` (the built-in tools)."""
    used = set(taken or ())
    out: list[MCPTool] = []
    for exposed in manager.exposed_tools():
        base = _UNSAFE.sub("_", exposed.exposed_name)[:MAX_NAME]
        name, n = base, 2
        while name in used:
            suffix = f"_{n}"
            name = base[: MAX_NAME - len(suffix)] + suffix
            n += 1
        used.add(name)
        out.append(MCPTool(exposed, manager, name))
    return out


async def connect_mcp(
    configs: list[MCPServerConfig],
    *,
    timeout: float = 15.0,
    allow_private: bool = False,
) -> MCPManager:
    """Connect every server, each through the URL guard and within ``timeout``."""

    async def connector(cfg: MCPServerConfig) -> Any:
        await check_url(cfg.url, allow_private=allow_private)
        try:
            return await asyncio.wait_for(connect_server(cfg), timeout)
        except TimeoutError as exc:
            raise TimeoutError(f"no answer within {timeout:g}s") from exc

    manager = MCPManager(configs, connector=connector)
    await manager.connect()
    return manager


def mcp_status(manager: MCPManager) -> list[dict[str, Any]]:
    """The `mcp.status` payload's servers."""
    return [
        {"name": s.id, "connected": s.connected, "tools": len(s.tools), "error": s.error}
        for s in manager.status()
    ]
