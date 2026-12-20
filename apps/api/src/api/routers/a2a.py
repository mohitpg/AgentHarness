"""
/a2a — this platform as an A2A (Agent2Agent) agent, for external clients.

  GET  /a2a/.well-known/agent-card.json   the agent card (public); also served
                                          at /.well-known/agent-card.json
  POST /a2a                               JSON-RPC 2.0: message/send, tasks/get,
                                          tasks/cancel

Callers authenticate with a personal API token (Settings → API tokens), which
acts as its user in one project. The mapping onto sessions:

  contextId  a session. A message without one starts a new session; with one,
             it continues that session (steering a run that is active, just
             like the desktop's composer).
  task id    the agent run the message queued (or the active run it joined).

Task states follow the run: queued → submitted, running → working, succeeded →
completed, failed → failed, cancelled → canceled, awaiting_input →
input-required (the agent asked a question, or waits for an approval that only
the desktop can give). The final answer is the task's artifact. Streaming and
push notifications aren't offered: poll tasks/get, or send with
`configuration.blocking` to wait up to A2A_WAIT_SECONDS.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from schemas import EventType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from store import EventBus, append_event, to_wire
from store.queue import active_agent_run, request_cancel

from api.config import get_settings
from api.db.session import get_db
from api.deps import Scope, get_token_scope
from api.models import RUN_ACTIVE, Event, Run
from api.routers.sessions import get_bus
from api.services.messages import submit_message

router = APIRouter()
well_known_router = APIRouter()

PROTOCOL_VERSION = "0.3.0"

STATES = {
    "queued": "submitted",
    "running": "working",
    "succeeded": "completed",
    "failed": "failed",
    "cancelled": "canceled",
    "awaiting_input": "input-required",
}

# JSON-RPC and A2A error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002
UNSUPPORTED_OPERATION = -32004


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ── Agent card ───────────────────────────────────────────────────────────────


def agent_card(request: Request) -> dict[str, Any]:
    settings = get_settings()
    base = (settings.public_base_url or str(request.base_url)).rstrip("/")
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "name": "AgentHarness",
        "description": (
            "A general agent working in one AgentHarness project: research on the web and "
            "in the project's documents, and code changes in the project's repository."
        ),
        "url": f"{base}/a2a",
        "preferredTransport": "JSONRPC",
        "version": settings.app_version,
        "capabilities": {"streaming": False, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "agent",
                "name": "Project agent",
                "description": (
                    "Give it a task in plain language. It plans, uses its tools (web, "
                    "documents, the repository, subagents) and answers when done."
                ),
                "tags": ["research", "code", "documents"],
            }
        ],
        "securitySchemes": {
            "bearer": {
                "type": "http",
                "scheme": "bearer",
                "description": "A personal API token from AgentHarness settings.",
            }
        },
        "security": [{"bearer": []}],
    }


@router.get("/.well-known/agent-card.json")
@router.get("/.well-known/agent.json")
async def get_agent_card(request: Request) -> dict[str, Any]:
    return agent_card(request)


@well_known_router.get("/.well-known/agent-card.json")
async def get_root_agent_card(request: Request) -> dict[str, Any]:
    return agent_card(request)


# ── JSON-RPC ─────────────────────────────────────────────────────────────────


def _reply(rid: Any, *, result: Any = None, error: RpcError | None = None) -> JSONResponse:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
    if error is not None:
        body["error"] = {"code": error.code, "message": error.message}
    else:
        body["result"] = result
    return JSONResponse(body)


@router.post("")
async def rpc(
    request: Request,
    scope: Scope = Depends(get_token_scope),
    db: AsyncSession = Depends(get_db),
    bus: EventBus = Depends(get_bus),
) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return _reply(None, error=RpcError(PARSE_ERROR, "Parse error"))
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" \
            or not isinstance(body.get("method"), str):
        rid = body.get("id") if isinstance(body, dict) else None
        return _reply(rid, error=RpcError(INVALID_REQUEST, "Invalid Request"))
    rid, method = body.get("id"), body["method"]
    params = body.get("params") or {}
    if not isinstance(params, dict):
        return _reply(rid, error=RpcError(INVALID_PARAMS, "params must be an object"))
    try:
        if method == "message/send":
            result = await _send(params, scope, db, bus)
        elif method == "tasks/get":
            result = await _task(db, await _run(db, scope, params.get("id")))
        elif method == "tasks/cancel":
            result = await _cancel(db, scope, bus, params.get("id"))
        elif method in ("message/stream", "tasks/resubscribe") or method.startswith(
            "tasks/pushNotificationConfig/"
        ):
            raise RpcError(UNSUPPORTED_OPERATION, f"{method} is not supported; poll tasks/get")
        else:
            raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")
    except (RpcError, HTTPException) as exc:
        # The response is a normal 200, so get_db would commit: drop any
        # half-done writes first.
        await db.rollback()
        if isinstance(exc, HTTPException):
            exc = RpcError(INVALID_PARAMS, str(exc.detail))
        return _reply(rid, error=exc)
    return _reply(rid, result=result)


def _text(parts: Any) -> str:
    texts = [
        p["text"] for p in parts or []
        if isinstance(p, dict) and isinstance(p.get("text"), str)
    ]
    return "\n\n".join(texts)


def _uuid(value: Any, what: str, code: int = INVALID_PARAMS) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise RpcError(code, f"Unknown {what}: {value!r}") from exc


async def _run(db: AsyncSession, scope: Scope, task_id: Any) -> Run:
    if not task_id:
        raise RpcError(INVALID_PARAMS, "params.id is required")
    run = await db.get(Run, _uuid(task_id, "task", TASK_NOT_FOUND))
    if (
        run is None
        or run.kind != "agent"
        or (run.user_id, run.project_id) != (scope.user_id, scope.project_id)
    ):
        raise RpcError(TASK_NOT_FOUND, "Task not found")
    return run


async def _session_for(db: AsyncSession, scope: Scope, message: dict[str, Any]) -> uuid.UUID:
    """The session a message belongs to: its contextId, its taskId's session,
    or a new one."""
    if message.get("contextId"):
        session_id = _uuid(message["contextId"], "contextId")
        # A context id the caller chose for a new conversation is accepted;
        # someone else's session is refused by submit_message.
        return session_id
    if message.get("taskId"):
        run = await _run(db, scope, message["taskId"])
        assert run.session_id is not None
        return run.session_id
    return uuid.uuid4()


async def _send(
    params: dict[str, Any], scope: Scope, db: AsyncSession, bus: EventBus
) -> dict[str, Any]:
    message = params.get("message")
    if not isinstance(message, dict):
        raise RpcError(INVALID_PARAMS, "params.message is required")
    text = _text(message.get("parts"))
    if not text.strip():
        raise RpcError(INVALID_PARAMS, "The message has no text part")
    session_id = await _session_for(db, scope, message)
    event, run_id = await submit_message(db, scope, session_id, text)
    wire = to_wire(event)
    await db.commit()
    await bus.publish(wire)

    run = await db.get(Run, run_id) if run_id else await active_agent_run(db, session_id)
    if run is None:  # the active run ended between the two statements
        raise RpcError(INTERNAL_ERROR, "No run picked the message up; send it again")
    configuration = params.get("configuration") or {}
    if isinstance(configuration, dict) and configuration.get("blocking"):
        await _wait(db, run, get_settings().a2a_wait_seconds)
    return await _task(db, run)


async def _wait(db: AsyncSession, run: Run, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while run.status in RUN_ACTIVE and time.monotonic() < deadline:
        await asyncio.sleep(1.0)
        await db.refresh(run)
        await db.commit()  # end the read's transaction; the next one sees new rows


async def _cancel(db: AsyncSession, scope: Scope, bus: EventBus, task_id: Any) -> dict[str, Any]:
    run = await _run(db, scope, task_id)
    if run.status not in RUN_ACTIVE:
        raise RpcError(TASK_NOT_CANCELABLE, f"The task is already {STATES.get(run.status)}")
    assert run.session_id is not None
    cancelled = await request_cancel(db, run.session_id)
    finished = None
    if cancelled is not None and cancelled.status == "cancelled":
        # Nobody had claimed it, so no runner will report the end.
        finished = await append_event(
            db, run.session_id, EventType.RUN_FINISHED,
            {"status": "cancelled", "reason": "cancelled"}, run_id=cancelled.id,
        )
    await db.commit()
    if finished is not None:
        await bus.publish(to_wire(finished))
    elif cancelled is not None:
        await bus.publish_cancel(str(cancelled.id))
    await db.refresh(run)
    return await _task(db, run)


def _agent_message(run: Run, text: str) -> dict[str, Any]:
    return {
        "kind": "message",
        "role": "agent",
        "messageId": uuid.uuid4().hex,
        "contextId": str(run.session_id),
        "taskId": str(run.id),
        "parts": [{"kind": "text", "text": text}],
    }


async def _task(db: AsyncSession, run: Run) -> dict[str, Any]:
    state = STATES.get(run.status, "unknown")
    events = list(
        (
            await db.execute(
                select(Event)
                .where(
                    Event.session_id == run.session_id,
                    Event.run_id == run.id,
                    Event.agent_id == "main",
                    Event.type.in_([
                        EventType.ASSISTANT_MESSAGE,
                        EventType.INPUT_REQUESTED,
                        EventType.APPROVAL_REQUESTED,
                    ]),
                )
                .order_by(Event.seq)
            )
        ).scalars()
    )
    stamp = run.finished_at or run.started_at or run.created_at or datetime.now(UTC)
    task: dict[str, Any] = {
        "kind": "task",
        "id": str(run.id),
        "contextId": str(run.session_id),
        "status": {"state": state, "timestamp": stamp.isoformat()},
    }
    answer = next(
        (
            str(e.payload.get("content") or "")
            for e in reversed(events)
            if e.type == EventType.ASSISTANT_MESSAGE and not e.payload.get("tool_calls")
            and e.payload.get("content")
        ),
        None,
    )
    if answer:
        task["artifacts"] = [{
            "artifactId": f"{run.id}-answer",
            "name": "answer",
            "parts": [{"kind": "text", "text": answer}],
        }]
    note: str | None = None
    if state == "input-required":
        waiting = next(
            (e for e in reversed(events)
             if e.type in (EventType.INPUT_REQUESTED, EventType.APPROVAL_REQUESTED)),
            None,
        )
        if waiting is not None and waiting.type == EventType.INPUT_REQUESTED:
            note = str(waiting.payload.get("question") or "")
        elif waiting is not None:
            note = (
                f"The agent is waiting for approval to run {waiting.payload.get('name')}. "
                "Approve or deny it in the AgentHarness app, or send another message to "
                "move on without it."
            )
    elif state == "failed" and run.error:
        note = run.error
    if note:
        task["status"]["message"] = _agent_message(run, note)
    return task
