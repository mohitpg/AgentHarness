"""
A live connection to one MCP server.

`connect_server(config)` opens the transport (streamable HTTP, SSE or a stdio
subprocess), performs the MCP `initialize` handshake, and returns an
`MCPConnection` that can list and call tools.

Each connection lives in a holder task of its own. The transports run anyio
task groups, which must be entered and exited in one task and, if the server
drops, cancel the task they run in: in the holder, that ends only this
connection, never the caller's run. Tool calls go through the session's
memory streams, which are safe to use from any task.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from contextlib import AsyncExitStack
from datetime import timedelta
from dataclasses import dataclass
from typing import Any

import httpx
from mcp import ClientSession, StdioServerParameters, types

from mcp_manager.config import MCPServerConfig, MCPTransport

logger = logging.getLogger(__name__)


class MCPToolError(RuntimeError):
    """An MCP tool returned an error result (``isError``)."""


@dataclass(frozen=True)
class MCPToolInfo:
    """A tool advertised by a server: name, description, JSON-Schema inputs."""

    name: str
    description: str
    input_schema: dict[str, Any]
    # The server's `readOnlyHint` annotation: the tool doesn't change anything.
    # Absent means "may write", so it asks before running in auto mode.
    read_only: bool = False


def _result_text(result: Any) -> str:
    """Flatten a `CallToolResult`'s content blocks into plain text."""
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
        else:  # non-text block (image/resource) â€” keep a readable placeholder
            kind = getattr(block, "type", type(block).__name__)
            parts.append(f"[{kind} content omitted]")
    return "\n".join(parts)


def tool_info(tool: Any) -> MCPToolInfo:
    annotations = getattr(tool, "annotations", None)
    return MCPToolInfo(
        name=tool.name,
        description=tool.description or "",
        input_schema=tool.inputSchema or {"type": "object", "properties": {}},
        read_only=bool(getattr(annotations, "readOnlyHint", False)),
    )


class MCPConnection:
    """An initialized MCP session, kept alive by its holder task."""

    def __init__(
        self,
        config: MCPServerConfig,
        session: ClientSession,
        holder: asyncio.Task[None],
        closing: asyncio.Event,
    ) -> None:
        self._config = config
        self._session = session
        self._holder = holder
        self._closing = closing

    @property
    def config(self) -> MCPServerConfig:
        return self._config

    async def list_tools(self) -> list[MCPToolInfo]:
        tools: list[MCPToolInfo] = []
        cursor: str | None = None
        while True:
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await self._session.list_tools(params=params)
            tools += [tool_info(t) for t in result.tools]
            cursor = getattr(result, "nextCursor", None)
            if not cursor:
                return tools

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        if self._holder.done():
            raise MCPToolError(f"the connection to MCP server '{self._config.id}' was lost")
        result = await self._session.call_tool(name, arguments or {})
        text = _result_text(result)
        if getattr(result, "isError", False):
            raise MCPToolError(text or f"tool '{name}' returned an error")
        return text

    async def aclose(self) -> None:
        await _stop(self._holder, self._closing)


def http_client(config: MCPServerConfig) -> httpx.AsyncClient:
    """The client for an HTTP server: its headers, a timeout, and no redirects
    (a redirect could point the runner at an internal address)."""
    return httpx.AsyncClient(
        headers=dict(config.headers),
        timeout=httpx.Timeout(config.timeout, read=max(config.timeout, 300.0)),
        follow_redirects=False,
    )


async def _open(stack: AsyncExitStack, config: MCPServerConfig) -> ClientSession:
    if config.transport == MCPTransport.HTTP:
        from mcp.client.streamable_http import streamable_http_client

        if not config.url:
            raise ValueError(f"http server '{config.id}' has no url")
        client = await stack.enter_async_context(http_client(config))
        read, write, _ = await stack.enter_async_context(
            streamable_http_client(config.url, http_client=client)
        )
    elif config.transport == MCPTransport.SSE:
        from mcp.client.sse import sse_client

        if not config.url:
            raise ValueError(f"sse server '{config.id}' has no url")
        read, write = await stack.enter_async_context(
            sse_client(config.url, headers=dict(config.headers) or None, timeout=config.timeout)
        )
    elif config.transport == MCPTransport.STDIO:
        from mcp.client.stdio import stdio_client

        if not config.command:
            raise ValueError(f"stdio server '{config.id}' has no command")
        params = StdioServerParameters(
            command=config.command,
            args=list(config.args),
            # Inherit the parent env (PATH, …), then layer the overrides on top.
            env={**os.environ, **config.env} if config.env else None,
            cwd=config.cwd,
        )
        read, write = await stack.enter_async_context(stdio_client(params))
    else:  # pragma: no cover - guarded by the enum
        raise ValueError(f"unknown transport '{config.transport}'")

    session = await stack.enter_async_context(
        ClientSession(read, write, read_timeout_seconds=timedelta(seconds=max(config.timeout, 300)))
    )
    await session.initialize()
    return session


async def _stop(holder: asyncio.Task[None], closing: asyncio.Event, grace: float = 5.0) -> None:
    closing.set()
    if holder.done():
        return
    try:
        await asyncio.wait_for(asyncio.shield(holder), grace)
    except (TimeoutError, asyncio.CancelledError):
        holder.cancel()
        with contextlib.suppress(BaseException):
            await holder
    except Exception:
        logger.debug("MCP holder task ended with an error", exc_info=True)


async def connect_server(config: MCPServerConfig) -> MCPConnection:
    """Open + initialize a connection to one MCP server.

    Raises if the transport can't be opened or the handshake fails. If the
    caller is cancelled (a connect timeout), the holder is stopped too, so a
    half-open transport never leaks.
    """
    ready: asyncio.Future[ClientSession] = asyncio.get_running_loop().create_future()
    closing = asyncio.Event()

    async def hold() -> None:
        try:
            async with AsyncExitStack() as stack:
                session = await _open(stack, config)
                ready.set_result(session)
                await closing.wait()
        except BaseException as exc:
            if not ready.done():
                if isinstance(exc, asyncio.CancelledError):
                    ready.cancel()
                else:
                    ready.set_exception(exc)
            elif not isinstance(exc, asyncio.CancelledError):
                logger.warning("MCP server '%s' disconnected: %s", config.id, exc)
            if isinstance(exc, asyncio.CancelledError):
                raise

    holder = asyncio.create_task(hold(), name=f"mcp:{config.id}")
    try:
        session = await asyncio.shield(ready)
    except BaseException:
        await _stop(holder, closing)
        raise
    return MCPConnection(config, session, holder, closing)
