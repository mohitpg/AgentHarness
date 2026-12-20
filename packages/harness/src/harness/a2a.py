"""
A minimal A2A (Agent2Agent) client, for the call_agent tool.

An external agent is a JSON-RPC 2.0 endpoint. We send `message/send` with a
text message (blocking) and, if the agent answers with a task that isn't
finished yet, poll `tasks/get` until it is or the time runs out.

The reply is either a Message or a Task. Its text comes from, in order: the
task's artifacts, its status message, or the last agent message in its
history. `contextId` (and `taskId` for a task waiting on input) let the model
continue the same conversation with another call.

Parts are read in both the current shape (`{"kind": "text", "text": ...}`) and
the older one (`{"type": "text", ...}`).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from harness.netguard import guarded_post_json

TERMINAL_STATES = frozenset({"completed", "canceled", "failed", "rejected"})
# The agent stopped and wants something from the caller.
PAUSED_STATES = frozenset({"input-required", "auth-required"})


class A2AError(RuntimeError):
    """The agent answered with a JSON-RPC error or something unreadable."""


@dataclass
class A2AReply:
    state: str  # completed | input-required | failed | … | message (a plain reply)
    text: str
    context_id: str | None = None
    task_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def parts_text(parts: Any) -> str:
    out: list[str] = []
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("text"), str):
            out.append(part["text"])
        elif "data" in part:
            out.append(str(part["data"]))
        elif isinstance(part.get("file"), dict):
            f = part["file"]
            out.append(f"[file: {f.get('name') or f.get('uri') or 'attachment'}]")
    return "\n".join(t for t in out if t)


def reply_from(result: Any) -> A2AReply:
    if not isinstance(result, dict):
        raise A2AError("the agent's reply has no result object")
    kind = result.get("kind") or result.get("type")
    if kind == "message" or ("parts" in result and "status" not in result):
        return A2AReply(
            state="message",
            text=parts_text(result.get("parts")),
            context_id=result.get("contextId"),
            task_id=result.get("taskId"),
            raw=result,
        )
    status = result.get("status") or {}
    state = str(status.get("state") or "unknown")
    texts = [parts_text(a.get("parts")) for a in result.get("artifacts") or []
             if isinstance(a, dict)]
    text = "\n\n".join(t for t in texts if t)
    if not text and isinstance(status.get("message"), dict):
        text = parts_text(status["message"].get("parts"))
    if not text:
        for msg in reversed(result.get("history") or []):
            if isinstance(msg, dict) and msg.get("role") == "agent":
                text = parts_text(msg.get("parts"))
                if text:
                    break
    return A2AReply(
        state=state,
        text=text,
        context_id=result.get("contextId"),
        task_id=result.get("id"),
        raw=result,
    )


@dataclass
class A2AClient:
    url: str
    http: httpx.AsyncClient
    headers: dict[str, str] = field(default_factory=dict)
    allow_private: bool = False
    poll_seconds: float = 2.0

    async def _rpc(self, method: str, params: dict[str, Any]) -> Any:
        body = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params}
        reply = await guarded_post_json(
            self.url, body, client=self.http, headers=self.headers,
            allow_private=self.allow_private,
        )
        if not isinstance(reply, dict):
            raise A2AError("the agent's reply is not a JSON-RPC object")
        if reply.get("error"):
            err = reply["error"]
            message = err.get("message") if isinstance(err, dict) else str(err)
            raise A2AError(f"the agent returned an error: {message}")
        return reply.get("result")

    async def send(
        self,
        text: str,
        *,
        context_id: str | None = None,
        task_id: str | None = None,
        timeout: float = 300.0,
    ) -> A2AReply:
        message: dict[str, Any] = {
            "kind": "message",
            "role": "user",
            "messageId": uuid.uuid4().hex,
            "parts": [{"kind": "text", "text": text}],
        }
        if context_id:
            message["contextId"] = context_id
        if task_id:
            message["taskId"] = task_id
        deadline = time.monotonic() + timeout
        reply = reply_from(await self._rpc("message/send", {
            "message": message,
            "configuration": {"blocking": True, "acceptedOutputModes": ["text/plain"]},
        }))
        while (
            reply.state not in TERMINAL_STATES | PAUSED_STATES | {"message"}
            and reply.task_id
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reply.state = f"{reply.state} (still running after {int(timeout)}s)"
                break
            await asyncio.sleep(min(self.poll_seconds, remaining))
            reply = reply_from(await self._rpc("tasks/get", {"id": reply.task_id}))
        return reply
