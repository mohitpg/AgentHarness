"""
A project's extensions, edited on the desktop's Settings page. All scoped to
the caller's active project (`X-Project-Id`); the runner loads the enabled
ones at the start of every run.

  GET/POST          /mcp-servers          remote MCP servers (streamable HTTP)
  PATCH/DELETE      /mcp-servers/{id}
  GET/POST          /a2a-agents           external agents for the call_agent tool
  PATCH/DELETE      /a2a-agents/{id}
  GET/POST          /definitions?kind=    custom subagents and skills
  PATCH/DELETE      /definitions/{id}

Headers (an Authorization header, an API key) are encrypted with
CREDENTIALS_KEY and never returned: a read lists their names only. Saving
headers without a key configured answers 503.
"""

from __future__ import annotations

import uuid
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from store import CredentialsUnavailable, encrypt_headers

from api.config import get_settings
from api.db.session import get_db
from api.deps import Scope, get_scope
from api.models import A2AAgent, Definition, McpServer
from api.schemas.extensions import (
    A2AAgentCreate,
    A2AAgentRead,
    A2AAgentUpdate,
    DefinitionCreate,
    DefinitionKind,
    DefinitionRead,
    DefinitionUpdate,
    McpServerCreate,
    McpServerRead,
    McpServerUpdate,
)

mcp_router = APIRouter()
a2a_agents_router = APIRouter()
definitions_router = APIRouter()

Row = TypeVar("Row", McpServer, A2AAgent, Definition)


async def _list(db: AsyncSession, model: type[Row], scope: Scope, *where: Any) -> list[Row]:
    result = await db.execute(
        select(model)
        .where(model.user_id == scope.user_id, model.project_id == scope.project_id, *where)
        .order_by(model.name)
    )
    return list(result.scalars().all())


async def _get(db: AsyncSession, model: type[Row], scope: Scope, row_id: uuid.UUID) -> Row:
    row = await db.get(model, row_id)
    if row is None or (row.user_id, row.project_id) != (scope.user_id, scope.project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return row


async def _save(db: AsyncSession, row: Row) -> Row:
    name = row.name  # a rollback expires the row
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"There is already one named {name!r}."
        ) from exc
    await db.refresh(row)
    return row


def _set_headers(row: McpServer | A2AAgent, headers: dict[str, str]) -> None:
    try:
        row.headers_encrypted = encrypt_headers(get_settings().credentials_key, headers)
    except CredentialsUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    row.header_names = sorted(k for k in headers if k.strip())


# ── MCP servers ──────────────────────────────────────────────────────────────


@mcp_router.get("", response_model=list[McpServerRead])
async def list_mcp_servers(
    scope: Scope = Depends(get_scope), db: AsyncSession = Depends(get_db)
) -> list[McpServer]:
    return await _list(db, McpServer, scope)


@mcp_router.post("", response_model=McpServerRead, status_code=status.HTTP_201_CREATED)
async def create_mcp_server(
    payload: McpServerCreate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> McpServer:
    row = McpServer(
        user_id=scope.user_id,
        project_id=scope.project_id,
        name=payload.name,
        url=payload.url,
        tool_allowlist=list(payload.tool_allowlist),
        enabled=payload.enabled,
    )
    _set_headers(row, payload.headers)
    db.add(row)
    return await _save(db, row)


@mcp_router.patch("/{server_id}", response_model=McpServerRead)
async def update_mcp_server(
    server_id: uuid.UUID,
    payload: McpServerUpdate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> McpServer:
    row = await _get(db, McpServer, scope, server_id)
    if payload.name is not None:
        row.name = payload.name
    if payload.url is not None:
        row.url = payload.url
    if payload.headers is not None:
        _set_headers(row, payload.headers)
    if payload.tool_allowlist is not None:
        row.tool_allowlist = list(payload.tool_allowlist)
    if payload.enabled is not None:
        row.enabled = payload.enabled
    return await _save(db, row)


@mcp_router.delete("/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mcp_server(
    server_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> None:
    await db.delete(await _get(db, McpServer, scope, server_id))
    await db.commit()


# ── External A2A agents ──────────────────────────────────────────────────────


@a2a_agents_router.get("", response_model=list[A2AAgentRead])
async def list_a2a_agents(
    scope: Scope = Depends(get_scope), db: AsyncSession = Depends(get_db)
) -> list[A2AAgent]:
    return await _list(db, A2AAgent, scope)


@a2a_agents_router.post("", response_model=A2AAgentRead, status_code=status.HTTP_201_CREATED)
async def create_a2a_agent(
    payload: A2AAgentCreate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> A2AAgent:
    row = A2AAgent(
        user_id=scope.user_id,
        project_id=scope.project_id,
        name=payload.name,
        url=payload.url,
        description=payload.description.strip(),
        enabled=payload.enabled,
    )
    _set_headers(row, payload.headers)
    db.add(row)
    return await _save(db, row)


@a2a_agents_router.patch("/{agent_id}", response_model=A2AAgentRead)
async def update_a2a_agent(
    agent_id: uuid.UUID,
    payload: A2AAgentUpdate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> A2AAgent:
    row = await _get(db, A2AAgent, scope, agent_id)
    if payload.name is not None:
        row.name = payload.name
    if payload.url is not None:
        row.url = payload.url
    if payload.description is not None:
        row.description = payload.description.strip()
    if payload.headers is not None:
        _set_headers(row, payload.headers)
    if payload.enabled is not None:
        row.enabled = payload.enabled
    return await _save(db, row)


@a2a_agents_router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_a2a_agent(
    agent_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> None:
    await db.delete(await _get(db, A2AAgent, scope, agent_id))
    await db.commit()


# ── Custom subagents and skills ──────────────────────────────────────────────


def _definition_read(row: Definition) -> DefinitionRead:
    cfg = row.config or {}
    return DefinitionRead(
        id=row.id,
        kind=row.kind,
        name=row.name,
        description=row.description,
        body=row.body,
        tools=cfg.get("tools"),
        model=cfg.get("model"),
        max_turns=cfg.get("max_turns"),
        enabled=row.enabled,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _agent_config(
    current: dict[str, Any], fields: set[str], payload: DefinitionCreate | DefinitionUpdate
) -> dict[str, Any]:
    """The agent-only settings, with the fields that were sent applied."""
    cfg = dict(current)
    if "tools" in fields:
        cfg["tools"] = list(payload.tools) if payload.tools else None
    if "model" in fields:
        cfg["model"] = (payload.model or "").strip() or None
    if "max_turns" in fields:
        cfg["max_turns"] = payload.max_turns
    return {k: v for k, v in cfg.items() if v is not None}


@definitions_router.get("", response_model=list[DefinitionRead])
async def list_definitions(
    kind: DefinitionKind | None = Query(default=None),
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> list[DefinitionRead]:
    where = [Definition.kind == kind] if kind else []
    return [_definition_read(r) for r in await _list(db, Definition, scope, *where)]


@definitions_router.post("", response_model=DefinitionRead, status_code=status.HTTP_201_CREATED)
async def create_definition(
    payload: DefinitionCreate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> DefinitionRead:
    row = Definition(
        user_id=scope.user_id,
        project_id=scope.project_id,
        kind=payload.kind,
        name=payload.name,
        description=payload.description,
        body=payload.body,
        config=_agent_config({}, payload.model_fields_set, payload)
        if payload.kind == "agent" else {},
        enabled=payload.enabled,
    )
    db.add(row)
    return _definition_read(await _save(db, row))


@definitions_router.patch("/{definition_id}", response_model=DefinitionRead)
async def update_definition(
    definition_id: uuid.UUID,
    payload: DefinitionUpdate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> DefinitionRead:
    row = await _get(db, Definition, scope, definition_id)
    if payload.name is not None:
        row.name = payload.name
    if payload.description is not None:
        row.description = payload.description
    if payload.body is not None:
        row.body = payload.body
    if payload.enabled is not None:
        row.enabled = payload.enabled
    if row.kind == "agent":
        row.config = _agent_config(row.config or {}, payload.model_fields_set, payload)
    return _definition_read(await _save(db, row))


@definitions_router.delete("/{definition_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_definition(
    definition_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> None:
    await db.delete(await _get(db, Definition, scope, definition_id))
    await db.commit()
