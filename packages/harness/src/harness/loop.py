"""
The agent loop over an append-only event log.

    stream the model → append assistant.message → run its tool calls
    (read-only ones in parallel, mutating ones in order) → append tool.results
    → repeat

It stops when the model answers without tool calls (and no user message
arrived meanwhile), on cancel, or at a turn, cost or time limit. Between steps
it pulls new events from the log, so a user message sent mid-run steers the
next step.

The loop holds no state the log doesn't: `AgentLoop` can be rebuilt from the
events at any point. On a rebuild, tool calls left unanswered by a crash are
resolved first: read-only calls are re-run, mutating calls get an
"interrupted" result so the model checks state before retrying.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from schemas import EventType, SessionEvent

from harness.context import build_messages, call_signature, pending_tool_calls
from harness.provider import (
    Delta,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
    parse_arguments,
)
from harness.tools.base import ToolContext, ToolRegistry, ToolResult, clip

logger = logging.getLogger(__name__)

INTERRUPTED = (
    "This call was interrupted before it finished (the agent restarted). It may or may not "
    "have taken effect: check the current state before retrying."
)
CANCELLED = "Not run: the user stopped the agent."


class EventSink(Protocol):
    """Where the loop writes. The runner's implementation appends under a lease."""

    async def append(
        self, type: str, payload: dict[str, Any], *, usage: Usage | None = None
    ) -> SessionEvent: ...

    async def delta(self, payload: dict[str, Any]) -> None: ...

    async def fetch_new(self, after_seq: int) -> list[SessionEvent]: ...


@dataclass
class LoopLimits:
    max_turns: int = 40
    max_cost_usd: float = 2.0
    max_seconds: float = 30 * 60
    # The same call (name + arguments) this many turns in a row gets an error
    # instead of running; two more and the run stops.
    max_repeats: int = 3


@dataclass
class LoopOutcome:
    status: str  # succeeded | cancelled
    reason: str  # done | cancelled | turn_limit | cost_limit | time_limit | repeated_calls
    seen_seq: int
    turns: int = 0
    usage: Usage = field(default_factory=Usage)


ImageResolver = Callable[[list[SessionEvent]], Awaitable[dict[str, str]]]


class AgentLoop:
    def __init__(
        self,
        *,
        provider: ModelProvider,
        sink: EventSink,
        tools: ToolRegistry,
        tool_context: ToolContext,
        model: str,
        system_prompt: str,
        history: list[SessionEvent],
        limits: LoopLimits | None = None,
        max_tokens: int | None = 8192,
        offer_tools: bool = True,
        resolve_images: ImageResolver | None = None,
        agent_id: str = "main",
    ) -> None:
        self.provider = provider
        self.sink = sink
        self.tools = tools
        self.ctx = tool_context
        self.model = model
        self.system_prompt = system_prompt
        self.events = list(history)
        self.limits = limits or LoopLimits()
        self.max_tokens = max_tokens
        self.offer_tools = offer_tools and len(tools) > 0
        self.resolve_images = resolve_images
        self.agent_id = agent_id
        # Seqs already in `events`, and how far the log has been read. Our own
        # appends don't move the cursor: a user message can land between them.
        self._known = {e.seq for e in self.events if e.seq is not None}
        self._cursor = max(self._known, default=0)
        self.turns = 0
        self.usage = Usage()
        self._repeats: dict[str, int] = {}
        self._started = time.monotonic()

    # ── public ────────────────────────────────────────────────────────────────
    async def run(self, cancel: asyncio.Event) -> LoopOutcome:
        await self._resolve_pending(cancel)
        while True:
            if cancel.is_set():
                return self._outcome("cancelled", "cancelled")
            await self._pull()
            limit = self._limit_reached()
            if limit:
                return self._outcome("succeeded", limit)

            response = await self._call_model(cancel)
            if response is None:
                return self._outcome("cancelled", "cancelled")

            if not response.tool_calls:
                # Steering: a user message that arrived while the model was
                # answering gets its own reply before the run ends.
                if await self._pull():
                    continue
                return self._outcome("succeeded", "done")

            stop = await self._run_tools(response.tool_calls, cancel)
            if stop:
                return self._outcome("succeeded", stop)

    # ── steps ─────────────────────────────────────────────────────────────────
    @property
    def seen_seq(self) -> int:
        """Every event up to here is in `events` (and so in the next context)."""
        return self._cursor

    async def _pull(self) -> bool:
        """Read the log past the cursor. True if a new user message arrived."""
        new = [e for e in await self.sink.fetch_new(self._cursor) if e.seq is not None]
        if not new:
            return False
        self._cursor = max(e.seq or 0 for e in new)
        fresh = [e for e in new if e.seq not in self._known]
        if not fresh:
            return False
        self._known.update(e.seq for e in fresh)
        self.events.extend(fresh)
        self.events.sort(key=lambda e: e.seq or 0)
        return any(e.type == EventType.USER_MESSAGE for e in fresh)

    def _record(self, event: SessionEvent) -> None:
        self.events.append(event)
        if event.seq is not None:
            self._known.add(event.seq)

    def _limit_reached(self) -> str | None:
        if self.turns >= self.limits.max_turns:
            return "turn_limit"
        if self.usage.cost_usd >= self.limits.max_cost_usd:
            return "cost_limit"
        if time.monotonic() - self._started >= self.limits.max_seconds:
            return "time_limit"
        return None

    async def _call_model(self, cancel: asyncio.Event) -> ModelResponse | None:
        images = await self.resolve_images(self.events) if self.resolve_images else None
        request = ModelRequest(
            model=self.model,
            messages=build_messages(
                self.system_prompt, self.events, agent_id=self.agent_id, images=images
            ),
            tools=self.tools.schemas() if self.offer_tools else [],
            max_tokens=self.max_tokens,
        )
        partial = ModelResponse(model=self.model)

        async def on_delta(delta: Delta) -> None:
            partial.content += delta.text
            payload: dict[str, Any] = {}
            if delta.text:
                payload["text"] = delta.text
            if delta.reasoning:
                payload["reasoning"] = delta.reasoning
            await self.sink.delta(payload)

        task = asyncio.create_task(self.provider.stream(request, on_delta))
        stopper = asyncio.create_task(cancel.wait())
        try:
            done, _ = await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopper.cancel()
        if task not in done:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            if partial.content:  # keep what the user already saw
                self._record(
                    await self.sink.append(
                        EventType.ASSISTANT_MESSAGE,
                        {"content": partial.content, "tool_calls": [], "model": self.model,
                         "finish_reason": "cancelled", "usage": {}},
                    )
                )
            return None

        response = task.result()
        self.turns += 1
        self.usage.input_tokens += response.usage.input_tokens
        self.usage.output_tokens += response.usage.output_tokens
        self.usage.cost_usd += response.usage.cost_usd
        payload: dict[str, Any] = {
            "content": response.content,
            "tool_calls": [c.to_dict() for c in response.tool_calls],
            "model": response.model,
            "finish_reason": response.finish_reason,
            "usage": {
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
                "cost_usd": response.usage.cost_usd,
            },
        }
        if response.reasoning:
            payload["reasoning"] = response.reasoning
        if response.reasoning_details:
            payload["reasoning_details"] = response.reasoning_details
        self._record(
            await self.sink.append(EventType.ASSISTANT_MESSAGE, payload, usage=response.usage)
        )
        return response

    async def _run_tools(self, calls: list[ToolCall], cancel: asyncio.Event) -> str | None:
        """Run one turn's calls. Returns a stop reason, or None to continue."""
        signatures = [call_signature(c) for c in calls]
        repeats = {s: self._repeats.get(s, 0) + 1 for s in signatures}
        self._repeats = repeats
        if any(n >= self.limits.max_repeats + 2 for n in repeats.values()):
            for call in calls:
                await self._append_result(call, ToolResult(CANCELLED, True))
            return "repeated_calls"

        # Batches: consecutive read-only calls together, each mutating call alone.
        batches: list[list[ToolCall]] = []
        for call in calls:
            tool = self.tools.get(call.name)
            read_only = tool is None or tool.read_only
            if read_only and batches and all(self._is_read_only(c) for c in batches[-1]):
                batches[-1].append(call)
            else:
                batches.append([call])

        for batch in batches:
            if cancel.is_set():
                for call in batch:
                    await self._append_result(call, ToolResult(CANCELLED, True))
                continue
            results = await asyncio.gather(
                *(self._execute(c, repeats[call_signature(c)]) for c in batch)
            )
            for call, result in zip(batch, results, strict=True):
                await self._append_result(call, result)
        return None

    def _is_read_only(self, call: ToolCall) -> bool:
        tool = self.tools.get(call.name)
        return tool is None or tool.read_only

    async def _execute(self, call: ToolCall, repeat_count: int = 1) -> ToolResult:
        tool = self.tools.get(call.name)
        if tool is None:
            return ToolResult(f"Unknown tool {call.name!r}.", True)
        if repeat_count >= self.limits.max_repeats:
            return ToolResult(
                f"You have made this exact {call.name} call {repeat_count} turns in a row. "
                "Its result won't change; try a different approach.",
                True,
            )
        try:
            args = parse_arguments(call.arguments)
        except ValueError as exc:
            return ToolResult(f"Invalid arguments (not a JSON object): {exc}", True)
        try:
            result = await tool.run(args, self.ctx)
        except Exception as exc:
            logger.warning("tool %s failed", call.name, exc_info=True)
            return ToolResult(f"{call.name} failed: {type(exc).__name__}: {exc}", True)
        return ToolResult(clip(result.output), result.is_error)

    async def _append_result(self, call: ToolCall, result: ToolResult) -> None:
        self._record(
            await self.sink.append(
                EventType.TOOL_RESULT,
                {
                    "call_id": call.id,
                    "name": call.name,
                    "output": result.output,
                    "is_error": result.is_error,
                },
            )
        )

    async def _resolve_pending(self, cancel: asyncio.Event) -> None:
        pending = pending_tool_calls(self.events, agent_id=self.agent_id)
        for call in pending:
            if cancel.is_set():
                await self._append_result(call, ToolResult(CANCELLED, True))
            elif self._is_read_only(call):
                await self._append_result(call, await self._execute(call))
            else:
                await self._append_result(call, ToolResult(INTERRUPTED, True))

    def _outcome(self, status: str, reason: str) -> LoopOutcome:
        return LoopOutcome(
            status=status, reason=reason, seen_seq=self.seen_seq, turns=self.turns,
            usage=self.usage,
        )
