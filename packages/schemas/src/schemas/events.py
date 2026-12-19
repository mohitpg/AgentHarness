"""
The session event wire contract.

A session's history is an append-only log of `SessionEvent`s, numbered by `seq`
within the session. The desktop folds the stream into its view with one reducer
(`apps/desktop/src/lib/session.ts`) that switches on `type`. Durable events are
stored in Postgres and replayed on reconnect; `assistant.delta` is live-only
(Redis), carries no `seq`, and is superseded by the `assistant.message` that
follows it.

Payloads, by type:

  user.message        {content, attachments: [{id, filename, content_type}]}
  assistant.delta     {text?, reasoning?}                         (live only)
  assistant.message   {content, reasoning?, reasoning_details?, tool_calls:
                       [{id, name, arguments}], model, usage, finish_reason}
  tool.result         {call_id, name, output, is_error}
  todo.updated        {todos: [{content, status}]}
  run.started         {kind, attempt}
  run.finished        {status: succeeded|failed|cancelled, reason?, error?}
  context.compacted   {summary, through_seq}                      
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class EventType(StrEnum):
    USER_MESSAGE = "user.message"
    ASSISTANT_DELTA = "assistant.delta"
    ASSISTANT_MESSAGE = "assistant.message"
    TOOL_RESULT = "tool.result"
    TODO_UPDATED = "todo.updated"
    RUN_STARTED = "run.started"
    RUN_FINISHED = "run.finished"
    CONTEXT_COMPACTED = "context.compacted"


# Types that are never persisted.
EPHEMERAL_TYPES = frozenset({EventType.ASSISTANT_DELTA})


class SessionEvent(BaseModel):
    session_id: str
    # None only for ephemeral events.
    seq: int | None = None
    run_id: str | None = None
    agent_id: str = "main"
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


def session_channel(session_id: str) -> str:
    """Redis pub/sub channel carrying a session's live events."""
    return f"session:{session_id}:events"


def cancel_channel(run_id: str) -> str:
    """Redis pub/sub channel that tells the runner holding ``run_id`` to stop."""
    return f"run:{run_id}:cancel"
