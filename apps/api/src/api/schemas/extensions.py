"""Pydantic DTOs for a project's extensions: MCP servers, external A2A agents,
custom subagents and skills, and personal API tokens.

Saved headers are write-only: reads return their names, never their values.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

# MCP server and A2A agent names: tools appear as "<name>__<tool>", so no "_".
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
# Subagent and skill names, as in the Markdown frontmatter.
DefinitionName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
ToolName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.*/-]{1,128}$")]
HeaderName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")]
Headers = dict[HeaderName, Annotated[str, StringConstraints(max_length=4096)]]
Url = Annotated[str, StringConstraints(min_length=1, max_length=2000, strip_whitespace=True)]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
Body = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100_000)
]


def check_url(value: str | None) -> str | None:
    if value is None:
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an http(s) URL")
    return value


class _HasUrl(BaseModel):
    @field_validator("url", check_fields=False)
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return check_url(value)


# ── MCP servers ──────────────────────────────────────────────────────────────


class McpServerCreate(_HasUrl):
    name: Slug
    url: Url
    headers: Headers = Field(default_factory=dict, max_length=20)
    tool_allowlist: list[ToolName] = Field(default_factory=list, max_length=200)
    enabled: bool = True


class McpServerUpdate(_HasUrl):
    """Only the fields sent change; ``headers`` replaces all saved headers
    ({} removes them)."""

    name: Slug | None = None
    url: Url | None = None
    headers: Headers | None = Field(default=None, max_length=20)
    tool_allowlist: list[ToolName] | None = Field(default=None, max_length=200)
    enabled: bool | None = None


class McpServerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    url: str
    header_names: list[str]
    tool_allowlist: list[str]
    enabled: bool
    created_at: datetime
    updated_at: datetime


# ── External A2A agents ──────────────────────────────────────────────────────


class A2AAgentCreate(_HasUrl):
    name: Slug
    url: Url
    description: str = Field(default="", max_length=2000)
    headers: Headers = Field(default_factory=dict, max_length=20)
    enabled: bool = True


class A2AAgentUpdate(_HasUrl):
    name: Slug | None = None
    url: Url | None = None
    description: str | None = Field(default=None, max_length=2000)
    headers: Headers | None = Field(default=None, max_length=20)
    enabled: bool | None = None


class A2AAgentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    url: str
    description: str
    header_names: list[str]
    enabled: bool
    created_at: datetime
    updated_at: datetime


# ── Custom subagents and skills ──────────────────────────────────────────────

DefinitionKind = Literal["agent", "skill"]


class DefinitionCreate(BaseModel):
    kind: DefinitionKind
    name: DefinitionName
    description: Description
    # The subagent's system prompt, or the skill's instructions.
    body: Body
    # Agents only. tools: None = every tool a subagent may have.
    tools: list[ToolName] | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=255)
    max_turns: int | None = Field(default=None, ge=1, le=200)
    enabled: bool = True


class DefinitionUpdate(BaseModel):
    name: DefinitionName | None = None
    description: Description | None = None
    body: Body | None = None
    tools: list[ToolName] | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, max_length=255)
    max_turns: int | None = Field(default=None, ge=1, le=200)
    enabled: bool | None = None


class DefinitionRead(BaseModel):
    id: uuid.UUID
    kind: str
    name: str
    description: str
    body: str
    tools: list[str] | None = None
    model: str | None = None
    max_turns: int | None = None
    enabled: bool
    created_at: datetime
    updated_at: datetime


# ── Personal API tokens ──────────────────────────────────────────────────────


class ApiTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    # None: never expires.
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class ApiTokenRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    prefix: str
    last_used_at: datetime | None
    expires_at: datetime | None
    created_at: datetime


class ApiTokenCreated(ApiTokenRead):
    # Shown once; only its hash is stored.
    token: str
