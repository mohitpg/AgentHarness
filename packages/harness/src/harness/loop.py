"""
The agent loop over an append-only event log.

    stream the model → append assistant.message → run its tool calls
    (read-only ones in parallel, mutating ones in order) → append tool.results
    → repeat

It stops when the model answers without tool calls (and no user message
arrived meanwhile), on cancel, or at a turn, cost or time limit. Between steps
it pulls new events from the log, so a user message sent mid-run steers the
next step, and `before_step` lets the runner react to them (merging commits the
user pushed).

Permissions: before a call runs, the `PermissionPolicy` allows, refuses or
asks. Asking appends `approval.requested` and waits for the API to append
`approval.resolved`. A user message sent instead of an answer counts as "no".
`ask_user` works the same way, answered by the user's next message. If nobody
answers within `input_timeout`, the loop parks: it returns `awaiting_input`,
the runner frees its slot, and answering queues a new run that picks up here.

The loop holds no state the log doesn't: `AgentLoop` can be rebuilt from the
events at any point. On a rebuild, tool calls left unanswered are resolved
first: read-only calls are re-run, approved calls that never started run now,
calls still waiting for an answer wait again, and mutating calls that may have
started get an "interrupted" result so the model checks state before retrying.

Context: before each model call the context is measured against the model's
window. Near the limit, old tool results are cleared first; if that isn't
enough, the history is summarised into a `context.compacted` event, and every
later rebuild starts from that summary.

Hooks (from the repo, run in the sandbox): post_tool hooks run after mutating
tools and a failure is appended to the tool's result; stop hooks run when the
model wants to finish, and a failure is handed back to it (at most
`MAX_STOP_HOOK_RETRIES` times a run).

Subagents are tools (`task`) that run their own `AgentLoop` under their own
agent_id; one parking (waiting for an approval) parks the parent too.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from schemas import EventType, SessionEvent

from harness.context import (
    approval_state,
    build_messages,
    call_signature,
    clear_old_tool_results,
    estimate_tokens,
    pending_tool_calls,
    render_transcript,
)
from harness.definitions import Hooks
from harness.permissions import PermissionPolicy
from harness.provider import (
    Delta,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
    complete,
    parse_arguments,
)
from harness.tools.base import ToolContext, ToolRegistry, ToolResult, clip

logger = logging.getLogger(__name__)

INTERRUPTED = (
    "This call was interrupted before it finished (the agent restarted). It may or may not "
    "have taken effect: check the current state before retrying."
)
CANCELLED = "Not run: the user stopped the agent."
DENIED = "Not run: the user denied this action. Don't retry it; adjust your approach or ask."
SUPERSEDED = (
    "Not run: the user sent a new message instead of approving it. Read their message and "
    "follow it."
)
ANSWERED = "The user answered in the message that follows."
ASK_USER = "ask_user"
MAX_STOP_HOOK_RETRIES = 2
# Compact once the context passes this share of (window - reply tokens).
COMPACT_AT = 0.8
COMPACT_PROMPT = """\
You are compacting an AI agent's conversation so it can continue with less
context. Write a summary that lets the agent carry on as if it had the full
history. Include: the user's requests (quote the latest one exactly), decisions
made, what has been done (files changed, commands run and their outcomes),
important facts found, errors still open, and the next steps. Be specific (paths,
names, numbers). Don't add anything that isn't in the transcript."""


class Parked(Exception):
    """Nobody answered in time: end the run as awaiting_input."""


class EventSink(Protocol):
    """Where the loop writes. The runner's implementation appends under a lease."""

    async def append(
        self, type: str, payload: dict[str, Any], *, usage: Usage | None = None
    ) -> SessionEvent: ...

    async def delta(self, payload: dict[str, Any]) -> None: ...

    async def fetch_new(self, after_seq: int) -> list[SessionEvent]: ...

    def for_agent(self, agent_id: str) -> EventSink:
        """The same log, appending under another agent_id (for subagents)."""
        ...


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
    status: str  # succeeded | cancelled | awaiting_input
    # done | cancelled | awaiting_input | turn_limit | cost_limit | time_limit | repeated_calls
    reason: str
    seen_seq: int
    turns: int = 0
    usage: Usage = field(default_factory=Usage)


ImageResolver = Callable[[list[SessionEvent]], Awaitable[dict[str, str]]]
# Called before each model call with the events that arrived since the last
# one (not the loop's own). May append events; the loop reads them after.
StepHook = Callable[[list[SessionEvent]], Awaitable[None]]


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
        policy: PermissionPolicy | None = None,
        before_step: StepHook | None = None,
        input_timeout: float = 600.0,
        poll_seconds: float = 1.0,
        context_window: int | None = None,
        compact_model: str | None = None,
        hooks: Hooks | None = None,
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
        self.policy = policy or PermissionPolicy(mode="auto")
        self.before_step = before_step
        self.input_timeout = input_timeout
        self.poll_seconds = poll_seconds
        self.context_window = context_window
        self.compact_model = compact_model or model
        self.hooks = hooks
        self._stop_retries = 0
        # Seqs already in `events`, and how far the log has been read. Our own
        # appends don't move the cursor: a user message can land between them.
        self._known = {e.seq for e in self.events if e.seq is not None}
        self._cursor = max(self._known, default=0)
        self._arrived: list[SessionEvent] = []
        self.turns = 0
        self.usage = Usage()
        self._repeats: dict[str, int] = {}
        self._started = time.monotonic()

    # ── public ────────────────────────────────────────────────────────────────
    async def run(self, cancel: asyncio.Event) -> LoopOutcome:
        try:
            return await self._run(cancel)
        except Parked:
            return self._outcome("awaiting_input", "awaiting_input")

    async def _run(self, cancel: asyncio.Event) -> LoopOutcome:
        await self._resolve_pending(cancel)
        while True:
            if cancel.is_set():
                return self._outcome("cancelled", "cancelled")
            await self._pull()
            arrived, self._arrived = self._arrived, []
            if self.before_step is not None and arrived:
                await self.before_step(arrived)
                await self._pull()
                self._arrived.clear()
            limit = self._limit_reached()
            if limit:
                return self._outcome("succeeded", limit)

            response = await self._call_model(cancel)
            if response is None:
                return self._outcome("cancelled", "cancelled")

            if not response.tool_calls:
                # Steering: a user message that arrived while the model was
                # answering gets its own reply before the run ends.
                if _has_user_message(await self._pull()):
                    continue
                if await self._stop_hook_failed():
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

    async def _pull(self) -> list[SessionEvent]:
        """Read the log past the cursor; returns the events new to the loop."""
        new = [e for e in await self.sink.fetch_new(self._cursor) if e.seq is not None]
        if not new:
            return []
        self._cursor = max(e.seq or 0 for e in new)
        fresh = [e for e in new if e.seq not in self._known]
        if not fresh:
            return []
        self._known.update(e.seq for e in fresh)
        self.events.extend(fresh)
        self.events.sort(key=lambda e: e.seq or 0)
        self._arrived.extend(fresh)
        return fresh

    def _record(self, event: SessionEvent) -> None:
        self.events.append(event)
        if event.seq is not None:
            self._known.add(event.seq)

    async def _append(self, type: str, payload: dict[str, Any]) -> SessionEvent:
        event = await self.sink.append(type, payload)
        self._record(event)
        return event

    async def _stop_hook_failed(self) -> bool:
        """Run the stop hooks; True if one failed and the model should fix it."""
        if not self.hooks or self._stop_retries >= MAX_STOP_HOOK_RETRIES:
            return False
        failure = await self.hooks.before_stop()
        if failure is None:
            return False
        self._stop_retries += 1
        await self._append(EventType.HOOK_RESULT, failure)
        return True

    async def _messages(self, images: dict[str, str] | None) -> list[dict[str, Any]]:
        """The context for the next call, cleared or compacted to fit the window."""
        messages = build_messages(
            self.system_prompt, self.events, agent_id=self.agent_id, images=images
        )
        if not self.context_window:
            return messages
        budget = int((self.context_window - (self.max_tokens or 0)) * COMPACT_AT)
        if estimate_tokens(messages) <= budget:
            return messages
        cleared = clear_old_tool_results(messages)
        if estimate_tokens(cleared) <= budget:
            return cleared
        await self._compact(cleared)
        return clear_old_tool_results(build_messages(
            self.system_prompt, self.events, agent_id=self.agent_id, images=images
        ))

    async def _compact(self, messages: list[dict[str, Any]]) -> None:
        """Summarise everything so far into a context.compacted event.

        Called only between steps, when every tool call has its result, so the
        cut never separates a call from its result.
        """
        through = max((e.seq or 0 for e in self.events), default=0)
        response = await complete(
            self.provider,
            ModelRequest(
                model=self.compact_model,
                messages=[
                    {"role": "system", "content": COMPACT_PROMPT},
                    {"role": "user", "content": render_transcript(messages)},
                ],
                max_tokens=4096,
            ),
        )
        self.usage.cost_usd += response.usage.cost_usd
        event = await self.sink.append(
            EventType.CONTEXT_COMPACTED,
            {"summary": response.content.strip() or "(no summary)", "through_seq": through},
            usage=response.usage,
        )
        self._record(event)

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
            messages=await self._messages(images),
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
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            if partial.content:  # keep what the user already saw
                await self._append(
                    EventType.ASSISTANT_MESSAGE,
                    {"content": partial.content, "tool_calls": [], "model": self.model,
                     "finish_reason": "cancelled", "usage": {}},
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
            read_only = self._is_read_only(call)
            if read_only and batches and all(self._is_read_only(c) for c in batches[-1]):
                batches[-1].append(call)
            else:
                batches.append([call])

        for batch in batches:
            if cancel.is_set():
                for call in batch:
                    await self._append_result(call, ToolResult(CANCELLED, True))
                continue
            # Permission checks (and any approvals) one call at a time, then
            # the allowed calls of the batch together.
            allowed: list[ToolCall] = []
            for call in batch:
                blocked = await self._gate(call, cancel)
                if blocked is None:
                    allowed.append(call)
                else:
                    await self._append_result(call, blocked)
            results = await asyncio.gather(
                *(self._execute(c, repeats[call_signature(c)]) for c in allowed),
                return_exceptions=True,
            )
            # Keep every finished result, then re-raise (a subagent parked, or
            # the lease was lost): a parked call is resumed on the next run.
            failure: BaseException | None = None
            for call, result in zip(allowed, results, strict=True):
                if isinstance(result, BaseException):
                    if failure is None or isinstance(failure, Parked):
                        failure = result  # anything else (LeaseLost) wins over Parked
                    continue
                await self._append_result(call, result)
            if failure is not None:
                raise failure
        return None

    def _is_read_only(self, call: ToolCall) -> bool:
        tool = self.tools.get(call.name)
        return tool is None or tool.read_only

    async def _gate(self, call: ToolCall, cancel: asyncio.Event) -> ToolResult | None:
        """None if ``call`` may run now; otherwise the result to record instead.

        ask_user is answered here, so it never reaches `_execute`.
        """
        tool = self.tools.get(call.name)
        if tool is None:
            return None  # _execute reports the unknown tool
        if call.name == ASK_USER:
            return await self._ask_user(call, cancel)
        try:
            args = parse_arguments(call.arguments)
        except ValueError:
            return None  # _execute reports the bad arguments
        decision = self.policy.decide(tool, args)
        if decision.action == "deny":
            return ToolResult(decision.reason or "Not allowed.", True)
        if decision.action == "ask":
            await self._append(
                EventType.APPROVAL_REQUESTED,
                {"call_id": call.id, "name": call.name, "arguments": call.arguments,
                 "reason": decision.reason},
            )
            return await self._await_approval(call, cancel)
        return None

    async def _await_approval(self, call: ToolCall, cancel: asyncio.Event) -> ToolResult | None:
        found = self._approval_answer(call.id, self.events)
        if found is None and self._user_spoke_since(EventType.APPROVAL_REQUESTED, call.id):
            return ToolResult(SUPERSEDED, True)  # they moved on while the run was parked
        while found is None:
            outcome, fresh = await self._wait(cancel)
            if outcome == "cancelled":
                return ToolResult(CANCELLED, True)
            found = self._approval_answer(call.id, fresh)
            if found is None and outcome == "user_message":
                return ToolResult(SUPERSEDED, True)
        if found.get("decision") != "allow":
            return ToolResult(DENIED, True)
        if found.get("remember"):
            self.policy.session_allowed.add(call.name)
        # From here a crash means "may have run": don't re-run it blindly.
        await self._append(EventType.TOOL_STARTED, {"call_id": call.id})
        return None

    def _user_spoke_since(self, type: str, call_id: str) -> bool:
        """A user message came after the ``type`` event for ``call_id``."""
        asked = next(
            (e.seq for e in self.events
             if e.type == type and str(e.payload.get("call_id")) == call_id),
            None,
        )
        return asked is not None and any(
            e.type == EventType.USER_MESSAGE and (e.seq or 0) > asked for e in self.events
        )

    @staticmethod
    def _approval_answer(call_id: str, events: list[SessionEvent]) -> dict[str, Any] | None:
        for event in events:
            if (
                event.type == EventType.APPROVAL_RESOLVED
                and str(event.payload.get("call_id")) == call_id
            ):
                return event.payload
        return None

    async def _ask_user(self, call: ToolCall, cancel: asyncio.Event) -> ToolResult:
        try:
            args = parse_arguments(call.arguments)
        except ValueError as exc:
            return ToolResult(f"Invalid arguments: {exc}", True)
        question = str(args.get("question") or "").strip()
        if not question:
            return ToolResult("question is required", True)
        asked = any(
            e.type == EventType.INPUT_REQUESTED and str(e.payload.get("call_id")) == call.id
            for e in self.events
        )
        if not asked:
            options = [str(o) for o in args.get("options") or []][:6]
            await self._append(
                EventType.INPUT_REQUESTED,
                {"call_id": call.id, "question": question, "options": options},
            )
        # Answered already (the user replied while the run was parked)?
        if self._user_spoke_since(EventType.INPUT_REQUESTED, call.id):
            return ToolResult(ANSWERED)
        while True:
            outcome, _ = await self._wait(cancel)
            if outcome == "cancelled":
                return ToolResult(CANCELLED, True)
            if outcome == "user_message":
                return ToolResult(ANSWERED)

    async def _wait(self, cancel: asyncio.Event) -> tuple[str, list[SessionEvent]]:
        """Wait for new events. Returns ("event" | "user_message" | "cancelled", the
        events that arrived). Raises `Parked` after `input_timeout` with nothing
        relevant.
        """
        deadline = time.monotonic() + self.input_timeout
        while True:
            fresh = await self._pull()
            if _has_user_message(fresh):
                return "user_message", fresh
            if any(e.type == EventType.APPROVAL_RESOLVED for e in fresh):
                return "event", fresh
            if cancel.is_set():
                return "cancelled", fresh
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Parked()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(cancel.wait(), min(self.poll_seconds, remaining))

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
            result = await tool.run_call(call.id, args, self.ctx)
            if self.hooks and not tool.read_only and not result.is_error:
                extra = await self.hooks.after_tool(call.name)
                if extra:
                    result = ToolResult(f"{result.output}\n\n{extra}", result.is_error)
        except Parked:
            raise
        except Exception as exc:
            logger.warning("tool %s failed", call.name, exc_info=True)
            return ToolResult(f"{call.name} failed: {type(exc).__name__}: {exc}", True)
        return ToolResult(clip(result.output), result.is_error)

    async def _append_result(self, call: ToolCall, result: ToolResult) -> None:
        await self._append(
            EventType.TOOL_RESULT,
            {
                "call_id": call.id,
                "name": call.name,
                "output": result.output,
                "is_error": result.is_error,
            },
        )

    async def _resolve_pending(self, cancel: asyncio.Event) -> None:
        for call in pending_tool_calls(self.events, agent_id=self.agent_id):
            if cancel.is_set():
                await self._append_result(call, ToolResult(CANCELLED, True))
                continue
            if call.name == ASK_USER:
                await self._append_result(call, await self._ask_user(call, cancel))
                continue
            state = approval_state(self.events, call.id)
            if state == "denied":
                result: ToolResult | None = ToolResult(DENIED, True)
            elif state == "requested":
                result = await self._await_approval(call, cancel)
            elif state == "allowed":
                await self._append(EventType.TOOL_STARTED, {"call_id": call.id})
                result = None
            elif state == "started" or not self._is_read_only(call):
                result = ToolResult(INTERRUPTED, True)
            else:  # read-only and never gated: re-run (through the policy again)
                result = await self._gate(call, cancel)
            if result is None:
                result = await self._execute(call)
            await self._append_result(call, result)

    def _outcome(self, status: str, reason: str) -> LoopOutcome:
        return LoopOutcome(
            status=status, reason=reason, seen_seq=self.seen_seq, turns=self.turns,
            usage=self.usage,
        )


def _has_user_message(events: list[SessionEvent]) -> bool:
    return any(e.type == EventType.USER_MESSAGE for e in events)

