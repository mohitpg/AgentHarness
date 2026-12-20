"""Pydantic DTOs for the /projects API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

NetworkMode = Literal["none", "allowlist", "full"]


class PermissionRuleIn(BaseModel):
    tool: str = Field(min_length=1, max_length=128)
    action: Literal["allow", "ask", "deny"]
    pattern: str | None = Field(default=None, max_length=500)


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)


class ProjectUpdate(BaseModel):
    """Every field optional; only the ones sent change."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    # "owner/name" to link a repository (checked against my GitHub
    # installations), or "" to unlink.
    repo: str | None = Field(default=None, max_length=255)
    installation_id: int | None = None
    default_branch: str | None = Field(default=None, max_length=255)
    instructions: str | None = Field(default=None, max_length=50_000)
    setup_script: str | None = Field(default=None, max_length=50_000)
    network_mode: NetworkMode | None = None
    permission_rules: list[PermissionRuleIn] | None = Field(default=None, max_length=200)


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    repo: str | None = None
    default_branch: str | None = None
    installation_id: int | None = None
    instructions: str | None = None
    setup_script: str | None = None
    network_mode: str = "allowlist"
    permission_rules: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
