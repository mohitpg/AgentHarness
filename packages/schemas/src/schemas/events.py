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
  tool.started        {call_id}        (only for approved calls: from here on a
                                        crash means "interrupted", not "re-run")
  approval.requested  {call_id, name, arguments, reason}
  approval.resolved   {call_id, decision: allow|deny, remember}  (written by the API)
  input.requested     {call_id, question, options?}   (ask_user; answered by the
                                                       next user.message)
  run.started         {kind, attempt}
  run.finished        {status: succeeded|failed|cancelled|awaiting_input, reason?, error?}
  sandbox.status      {status: preparing|ready|error, detail?}
  git.updated         {branch, sha?, source: desktop}  (the user pushed; written by
                                                       the API, merged between steps)
  git.sync            {status: merged|conflict|error, branch, files?, detail?}
  git.pushed          {branch, sha, commits}
  pr.opened           {url, number, title, created}
  context.compacted   {summary, through_seq}   (per agent_id: that agent's context
                                               restarts from the summary)
  subagent.started    {agent, description, prompt}   (agent_id "task:<call_id>":
                       the subagent's own events follow under that agent_id; the
                       parent's tool.result for <call_id> is its final answer)
  hook.result         {hook: stop, command, exit_code, output}   (a failing stop
                       hook: the agent is asked to fix it and continue)
  mcp.status          {servers: [{name, connected, tools, error}]}   (the project's
                       MCP servers, as connected at the start of a run)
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
    TOOL_STARTED = "tool.started"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_RESOLVED = "approval.resolved"
    INPUT_REQUESTED = "input.requested"
    RUN_STARTED = "run.started"
    RUN_FINISHED = "run.finished"
    SANDBOX_STATUS = "sandbox.status"
    GIT_UPDATED = "git.updated"
    GIT_SYNC = "git.sync"
    GIT_PUSHED = "git.pushed"
    PR_OPENED = "pr.opened"
    CONTEXT_COMPACTED = "context.compacted"
    SUBAGENT_STARTED = "subagent.started"
    HOOK_RESULT = "hook.result"
    MCP_STATUS = "mcp.status"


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
