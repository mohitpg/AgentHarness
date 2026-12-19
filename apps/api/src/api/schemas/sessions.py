"""Pydantic DTOs for the /sessions API."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class SessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str | None
    status: str
    model: str | None
    permission_mode: str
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


class SessionUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)


class MessageCreate(BaseModel):
    content: str = Field(default="", max_length=200_000)
    attachment_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)


class MessageAccepted(BaseModel):
    seq: int
    # The run queued for this message, or None when a run was already active
    # (it picks the message up between steps).
    run_id: uuid.UUID | None


class InterruptResult(BaseModel):
    run_id: uuid.UUID | None
