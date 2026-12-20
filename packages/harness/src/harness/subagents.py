"""
Subagents: a `task` call runs another `AgentLoop` with its own context.

The child writes to the same session log under agent_id ``task:<call_id>``,
starting with a `subagent.started` event that holds its prompt, and sees only
its own events (plus approval answers, which the API writes as "main"). It
returns only its final message, as the parent's tool result.

Because the agent_id comes from the call id, a `task` call left unanswered by a
crash resumes the child from its own events: the call counts as read-only, so
the parent re-runs it, and the child rebuilds exactly where it was. If the
child already finished, its last message is returned without another model
call. If the child parks (an approval nobody answered in time), the parent
parks too, and the next run resumes both.

One level deep: children get no `task` tool (nor ask_user, todo_write or
create_pull_request, which belong to the main agent).
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from schemas import EventType, SessionEvent

from harness.definitions import AgentDefinition, Hooks
from harness.loop import AgentLoop, EventSink, LoopLimits, Parked
from harness.permissions import PermissionPolicy
from harness.provider import ModelProvider, Usage
from harness.tools.base import ToolContext, ToolRegistry, ToolResult

MAIN_ONLY_TOOLS = ("task", "ask_user", "todo_write", "create_pull_request")


def subagent_id(call_id: str) -> str:
    return f"task:{call_id}"[:64]


class ScopedSink:
    """A child's view of the log: its own events, plus approval answers."""

    def __init__(self, inner: EventSink, agent_id: str) -> None:
        self.inner = inner
        self.agent_id = agent_id

    async def append(
        self, type: str, payload: dict[str, Any], *, usage: Usage | None = None
    ) -> SessionEvent:
        return await self.inner.append(type, payload, usage=usage)

    async def delta(self, payload: dict[str, Any]) -> None:
        return None  # a child's tokens aren't streamed; its finished messages are

    async def fetch_new(self, after_seq: int) -> list[SessionEvent]:
        return [
            e for e in await self.inner.fetch_new(after_seq)
            if e.agent_id == self.agent_id or e.type == EventType.APPROVAL_RESOLVED
        ]

    def for_agent(self, agent_id: str) -> EventSink:
        raise RuntimeError("subagents can't start subagents")


def _final_answer(events: list[SessionEvent], agent_id: str) -> str | None:
    """The child's last message, if it ended without tool calls."""
    for event in reversed(events):
        if event.agent_id != agent_id or event.type != EventType.ASSISTANT_MESSAGE:
            continue
        if event.payload.get("tool_calls"):
            return None
        return str(event.payload.get("content") or "")
    return None


@dataclass
class SubagentRunner:
    """Everything a `task` call needs, set up once per run by the runner."""

    provider: ModelProvider
    sink: EventSink
    tools: ToolRegistry  # the parent's; filtered per subagent
    tool_context: ToolContext
    policy: PermissionPolicy
    agents: dict[str, AgentDefinition]
    model: str  # default subagent model
    cancel: asyncio.Event
    context_prompt: str = ""  # appended to every subagent's own prompt
    limits: LoopLimits = field(default_factory=LoopLimits)
    max_tokens: int | None = 8192
    hooks: Hooks | None = None
    input_timeout: float = 600.0
    compact_model: str | None = None
    # model id → context window, for compaction (None: never compact).
    context_window: Callable[[str], Awaitable[int | None]] | None = None

    async def run(self, call_id: str, agent: str, description: str, prompt: str) -> ToolResult:
        definition = self.agents.get(agent)
        if definition is None:
            return ToolResult(
                f"No subagent named {agent!r}. Available: {', '.join(sorted(self.agents))}.", True
            )
        if not prompt.strip():
            return ToolResult("prompt is required", True)
        agent_id = subagent_id(call_id)
        sink = ScopedSink(self.sink.for_agent(agent_id), agent_id)
        history = await sink.fetch_new(0)
        if not any(e.agent_id == agent_id for e in history):
            history.append(await sink.append(
                EventType.SUBAGENT_STARTED,
                {"agent": definition.name, "description": description, "prompt": prompt},
            ))
        else:
            done = _final_answer(history, agent_id)
            if done is not None:
                return ToolResult(done or "(the subagent returned no answer)")

        tools = self.tools.without(*MAIN_ONLY_TOOLS)
        if definition.tools is not None:
            tools = tools.only(definition.tools)
        model = definition.model or self.model
        loop = AgentLoop(
            provider=self.provider,
            sink=sink,
            tools=tools,
            tool_context=dataclasses.replace(self.tool_context, subagents=None),
            model=model,
            system_prompt="\n\n".join(p for p in (definition.prompt, self.context_prompt) if p),
            history=history,
            limits=LoopLimits(
                max_turns=definition.max_turns,
                max_cost_usd=self.limits.max_cost_usd,
                max_seconds=self.limits.max_seconds,
                max_repeats=self.limits.max_repeats,
            ),
            max_tokens=self.max_tokens,
            agent_id=agent_id,
            policy=self.policy,
            input_timeout=self.input_timeout,
            context_window=await self.context_window(model) if self.context_window else None,
            compact_model=self.compact_model,
            hooks=self.hooks.without_stop() if self.hooks else None,
        )
        outcome = await loop.run(self.cancel)
        if outcome.status == "awaiting_input":
            raise Parked()
        if outcome.status == "cancelled":
            return ToolResult("The subagent was stopped by the user.", True)
        answer = _final_answer(loop.events, agent_id)
        if outcome.reason != "done":
            last = next(
                (str(e.payload.get("content") or "") for e in reversed(loop.events)
                 if e.agent_id == agent_id and e.type == EventType.ASSISTANT_MESSAGE),
                "",
            )
            return ToolResult(
                f"The subagent stopped early ({outcome.reason}) after {outcome.turns} turns. "
                f"Its last message:\n\n{last or '(none)'}",
                True,
            )
        return ToolResult(answer or "(the subagent returned no answer)")
