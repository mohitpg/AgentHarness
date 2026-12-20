"""Pydantic DTOs for the /sessions API."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PermissionMode = Literal["plan", "auto", "ask"]


class SessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str | None
    status: str
    model: str | None
    permission_mode: str
    base_branch: str | None = None
    work_branch: str | None = None
    last_seq: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    created_at: datetime
    updated_at: datetime


class SessionCreate(BaseModel):
    # The desktop picks the id for a draft chat, so the first message can be
    # sent before the create round-trip lands; reusing an id is idempotent.
    id: uuid.UUID | None = None
    title: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    permission_mode: PermissionMode | None = None


class SessionUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    permission_mode: PermissionMode | None = None


class MessageCreate(BaseModel):
    content: str = Field(default="", max_length=200_000)
    attachment_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    # Used only when this message creates the session (a draft's first message).
    model: str | None = Field(default=None, max_length=255)
    permission_mode: PermissionMode | None = None


class ApprovalAnswer(BaseModel):
    decision: Literal["allow", "deny"]
    # Allow this tool without asking for the rest of the session.
    remember: bool = False


class ApprovalAccepted(BaseModel):
    seq: int
    run_id: uuid.UUID | None


class GitNotify(BaseModel):
    """The desktop pushed commits to the session branch."""

    sha: str | None = Field(default=None, max_length=64)


class DiffFile(BaseModel):
    filename: str
    status: str
    additions: int = 0
    deletions: int = 0
    patch: str | None = None
    previous_filename: str | None = None


class SessionDiff(BaseModel):
    base: str | None
    head: str | None
    ahead_by: int = 0
    behind_by: int = 0
    html_url: str | None = None
    files: list[DiffFile] = Field(default_factory=list)
    # Why there's nothing to show (no repo, branch not pushed yet …).
    note: str | None = None


def diff_files(items: list[dict[str, Any]]) -> list[DiffFile]:
    return [
        DiffFile(
            filename=str(f.get("filename")),
            status=str(f.get("status") or "modified"),
            additions=int(f.get("additions") or 0),
            deletions=int(f.get("deletions") or 0),
            patch=f.get("patch"),
            previous_filename=f.get("previous_filename"),
        )
        for f in items
    ]


class MessageAccepted(BaseModel):
    seq: int
    # The run queued for this message, or None when a run was already active
    # (it picks the message up between steps).
    run_id: uuid.UUID | None


class InterruptResult(BaseModel):
    run_id: uuid.UUID | None
