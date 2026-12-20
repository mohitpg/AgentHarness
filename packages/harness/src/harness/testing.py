"""
Test doubles: a scripted model provider and an in-memory event sink.

    provider = ScriptedProvider([
        reply(tool_calls=[call("web_search", query="x")]),
        reply("Here is the answer."),
    ])
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from typing import Any

from schemas import SessionEvent

from harness.provider import Delta, DeltaCallback, ModelRequest, ModelResponse, ToolCall, Usage


def call(name: str, call_id: str | None = None, **arguments: Any) -> ToolCall:
    return ToolCall(id=call_id or f"call_{uuid.uuid4().hex[:8]}", name=name,
                    arguments=json.dumps(arguments))


def reply(
    content: str = "", *, tool_calls: list[ToolCall] | None = None, cost: float = 0.0
) -> ModelResponse:
    return ModelResponse(
        content=content,
        tool_calls=tool_calls or [],
        finish_reason="tool_calls" if tool_calls else "stop",
        model="test/model",
        usage=Usage(input_tokens=10, output_tokens=5, cost_usd=cost),
    )


Step = ModelResponse | Callable[[ModelRequest], ModelResponse]


class ScriptedProvider:
    """Returns the scripted responses in order and records every request.

    A step may be a callable, to inspect the request or to block (await an
    event) before answering. ``hang=True`` makes calls past the script wait
    forever, to test cancellation.
    """

    def __init__(self, steps: list[Step], *, hang: bool = False) -> None:
        self.steps = list(steps)
        self.requests: list[ModelRequest] = []
        self.hang = hang
        self.started = asyncio.Event()

    async def stream(self, request: ModelRequest, on_delta: DeltaCallback | None = None
                     ) -> ModelResponse:
        self.requests.append(request)
        self.started.set()
        if not self.steps:
            if self.hang:
                if on_delta is not None:
                    await on_delta(Delta(text="partial "))
                await asyncio.Event().wait()
            raise AssertionError("ScriptedProvider ran out of steps")
        step = self.steps.pop(0)
        response = step(request) if callable(step) else step
        if on_delta is not None and response.content:
            await on_delta(Delta(text=response.content))
        return response


class MemorySink:
    """An `EventSink` over a list, shared with a fake 'API' that adds user messages."""

    def __init__(self, session_id: str = "s1", history: list[SessionEvent] | None = None) -> None:
        self.session_id = session_id
        self.events: list[SessionEvent] = list(history or [])
        self.deltas: list[dict[str, Any]] = []
        # Called after each append; tests use it to inject a user message mid-run.
        self.after_append: Callable[[SessionEvent], None] | None = None

    @property
    def last_seq(self) -> int:
        return max((e.seq or 0 for e in self.events), default=0)

    def add(self, type: str, payload: dict[str, Any], agent_id: str = "main") -> SessionEvent:
        event = SessionEvent(session_id=self.session_id, seq=self.last_seq + 1,
                             agent_id=agent_id, type=type, payload=payload)
        self.events.append(event)
        return event

    def user(self, content: str) -> SessionEvent:
        return self.add("user.message", {"content": content, "attachments": []})

    async def append(self, type: str, payload: dict[str, Any], *, usage: Usage | None = None
                     ) -> SessionEvent:
        event = self.add(type, payload)
        if self.after_append is not None:
            self.after_append(event)
        return event

    async def delta(self, payload: dict[str, Any]) -> None:
        self.deltas.append(payload)

    async def fetch_new(self, after_seq: int) -> list[SessionEvent]:
        return [e for e in self.events if (e.seq or 0) > after_seq]

    def for_agent(self, agent_id: str) -> _AgentView:
        return _AgentView(self, agent_id)

    def of_type(self, type: str) -> list[SessionEvent]:
        return [e for e in self.events if e.type == type]


class _AgentView:
    """`MemorySink.for_agent`: the same list, appending under another agent_id."""

    def __init__(self, sink: MemorySink, agent_id: str) -> None:
        self.sink = sink
        self.agent_id = agent_id

    async def append(self, type: str, payload: dict[str, Any], *, usage: Usage | None = None
                     ) -> SessionEvent:
        event = self.sink.add(type, payload, agent_id=self.agent_id)
        if self.sink.after_append is not None:
            self.sink.after_append(event)
        return event

    async def delta(self, payload: dict[str, Any]) -> None:
        return None

    async def fetch_new(self, after_seq: int) -> list[SessionEvent]:
        return await self.sink.fetch_new(after_seq)

    def for_agent(self, agent_id: str) -> _AgentView:
        return _AgentView(self.sink, agent_id)
