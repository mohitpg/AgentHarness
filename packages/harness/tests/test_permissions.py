"""Permission modes, approvals, ask_user and parking, against an in-memory log."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from harness.loop import ANSWERED, DENIED, SUPERSEDED, AgentLoop
from harness.permissions import PLAN_REFUSAL, PermissionPolicy, PermissionRule
from harness.testing import MemorySink, ScriptedProvider, call, reply
from harness.tools.base import Tool, ToolContext, ToolRegistry, ToolResult
from harness.tools.code import AskUserTool


class Probe(Tool):
    parameters = {"type": "object", "properties": {"command": {"type": "string"}}}

    def __init__(self, name: str, *, read_only: bool, risk: str | None = None) -> None:
        self.name = name
        self.description = name
        self.read_only = read_only
        self.risk_level = risk
        self.runs: list[dict[str, Any]] = []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        self.runs.append(args)
        return ToolResult(f"{self.name} ran")


def _ctx() -> ToolContext:
    return ToolContext(session_id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4())


def _loop(provider, sink, tools, policy=None, **kw) -> AgentLoop:  # type: ignore[no-untyped-def]
    return AgentLoop(
        provider=provider, sink=sink, tools=tools, tool_context=_ctx(), model="m",
        system_prompt="sys", history=list(sink.events), policy=policy,
        poll_seconds=0.01, **kw,
    )


# ── policy ────────────────────────────────────────────────────────────────────
def test_modes() -> None:
    read = Probe("grep", read_only=True)
    bash = Probe("bash", read_only=False)
    pr = Probe("create_pull_request", read_only=False, risk="external")

    auto = PermissionPolicy(mode="auto")
    assert [auto.decide(t, {}).action for t in (read, bash, pr)] == ["allow", "allow", "ask"]
    ask = PermissionPolicy(mode="ask")
    assert [ask.decide(t, {}).action for t in (read, bash, pr)] == ["allow", "ask", "ask"]
    plan = PermissionPolicy(mode="plan")
    assert [plan.decide(t, {}).action for t in (read, bash, pr)] == ["allow", "deny", "deny"]
    assert plan.decide(bash, {}).reason == PLAN_REFUSAL


def test_rules_override_the_mode_and_deny_wins() -> None:
    bash = Probe("bash", read_only=False)
    policy = PermissionPolicy(
        mode="auto",
        rules=[
            PermissionRule("bash", "ask", "git push*"),
            PermissionRule("*", "deny", "rm -rf /*"),
            PermissionRule("bash", "allow"),
        ],
    )
    assert policy.decide(bash, {"command": "ls"}).action == "allow"
    assert policy.decide(bash, {"command": "git push origin x"}).action == "ask"
    assert policy.decide(bash, {"command": "rm -rf /etc"}).action == "deny"
    # Plan mode can't be loosened by an allow rule.
    policy.mode = "plan"
    assert policy.decide(bash, {"command": "ls"}).action == "deny"


def test_rules_parse_and_skip_garbage() -> None:
    policy = PermissionPolicy.build("weird", [{"tool": "bash", "action": "deny"}, {"x": 1}])
    assert policy.mode == "auto"
    assert policy.rules == [PermissionRule("bash", "deny")]


# ── approvals in the loop ─────────────────────────────────────────────────────
def _answer_when_asked(sink: MemorySink, decision: str, remember: bool = False) -> None:
    def hook(event) -> None:  # type: ignore[no-untyped-def]
        if event.type == "approval.requested":
            sink.add("approval.resolved", {"call_id": event.payload["call_id"],
                                           "decision": decision, "remember": remember})
    sink.after_append = hook


async def test_an_approved_call_runs_after_tool_started() -> None:
    pr = Probe("create_pull_request", read_only=False, risk="external")
    sink = MemorySink()
    sink.user("open a PR")
    _answer_when_asked(sink, "allow")
    provider = ScriptedProvider([reply(tool_calls=[call("create_pull_request", "c1")]),
                                 reply("done")])
    outcome = await _loop(provider, sink, ToolRegistry([pr])).run(asyncio.Event())

    assert outcome.reason == "done" and len(pr.runs) == 1
    types = [e.type for e in sink.events]
    assert types.index("approval.resolved") < types.index("tool.started") < types.index(
        "tool.result")


async def test_a_denied_call_does_not_run() -> None:
    pr = Probe("create_pull_request", read_only=False, risk="external")
    sink = MemorySink()
    sink.user("open a PR")
    _answer_when_asked(sink, "deny")
    provider = ScriptedProvider([reply(tool_calls=[call("create_pull_request")]), reply("ok")])
    await _loop(provider, sink, ToolRegistry([pr])).run(asyncio.Event())

    assert pr.runs == []
    [result] = sink.of_type("tool.result")
    assert result.payload["output"] == DENIED and result.payload["is_error"]


async def test_allow_for_the_session_stops_asking() -> None:
    bash = Probe("bash", read_only=False)
    sink = MemorySink()
    sink.user("go")
    _answer_when_asked(sink, "allow", remember=True)
    provider = ScriptedProvider([
        reply(tool_calls=[call("bash", command="a")]),
        reply(tool_calls=[call("bash", command="b")]),
        reply("done"),
    ])
    await _loop(provider, sink, ToolRegistry([bash]), PermissionPolicy(mode="ask")).run(
        asyncio.Event())

    assert len(bash.runs) == 2
    assert len(sink.of_type("approval.requested")) == 1


async def test_a_new_message_instead_of_an_answer_supersedes_the_call() -> None:
    bash = Probe("bash", read_only=False)
    sink = MemorySink()
    sink.user("go")

    def hook(event) -> None:  # type: ignore[no-untyped-def]
        if event.type == "approval.requested":
            sink.user("no wait, do something else")
    sink.after_append = hook
    provider = ScriptedProvider([reply(tool_calls=[call("bash", command="x")]), reply("ok")])
    await _loop(provider, sink, ToolRegistry([bash]), PermissionPolicy(mode="ask")).run(
        asyncio.Event())

    assert bash.runs == []
    assert sink.of_type("tool.result")[0].payload["output"] == SUPERSEDED


async def test_no_answer_parks_and_a_new_run_resumes() -> None:
    bash = Probe("bash", read_only=False)
    sink = MemorySink()
    sink.user("go")
    provider = ScriptedProvider([reply(tool_calls=[call("bash", "c1", command="make")])])
    policy = PermissionPolicy(mode="ask")
    outcome = await _loop(provider, sink, ToolRegistry([bash]), policy, input_timeout=0.05).run(
        asyncio.Event())
    assert outcome.status == "awaiting_input" and bash.runs == []
    assert sink.of_type("tool.result") == []

    # The user answers later; the API queues a run that rebuilds from the log.
    sink.add("approval.resolved", {"call_id": "c1", "decision": "allow", "remember": False})
    provider2 = ScriptedProvider([reply("built")])
    outcome = await _loop(provider2, sink, ToolRegistry([bash]), PermissionPolicy(mode="ask")
                          ).run(asyncio.Event())
    assert outcome.reason == "done" and len(bash.runs) == 1
    assert [e.type for e in sink.events][-4:] == [
        "approval.resolved", "tool.started", "tool.result", "assistant.message"]


async def test_a_started_call_without_result_is_interrupted_on_rebuild() -> None:
    bash = Probe("bash", read_only=False)
    sink = MemorySink()
    sink.user("go")
    sink.add("assistant.message", {"content": "", "tool_calls": [
        {"id": "c1", "name": "bash", "arguments": "{}"}]})
    sink.add("approval.requested", {"call_id": "c1", "name": "bash", "arguments": "{}"})
    sink.add("approval.resolved", {"call_id": "c1", "decision": "allow"})
    sink.add("tool.started", {"call_id": "c1"})
    await _loop(ScriptedProvider([reply("ok")]), sink, ToolRegistry([bash])).run(asyncio.Event())

    assert bash.runs == []
    assert "interrupted" in sink.of_type("tool.result")[0].payload["output"]


# ── ask_user ──────────────────────────────────────────────────────────────────
async def test_ask_user_waits_for_the_next_message() -> None:
    sink = MemorySink()
    sink.user("set it up")

    def hook(event) -> None:  # type: ignore[no-untyped-def]
        if event.type == "input.requested":
            sink.user("use Postgres")
    sink.after_append = hook
    provider = ScriptedProvider([
        reply(tool_calls=[call("ask_user", question="Which database?", options=["a", "b"])]),
        reply("Postgres it is"),
    ])
    await _loop(provider, sink, ToolRegistry([AskUserTool()])).run(asyncio.Event())

    [asked] = sink.of_type("input.requested")
    assert asked.payload["options"] == ["a", "b"]
    assert sink.of_type("tool.result")[0].payload["output"] == ANSWERED
    # The answer follows the tool result in the next context.
    roles = [m["role"] for m in provider.requests[1].messages]
    assert roles[-2:] == ["tool", "user"]


async def test_ask_user_parks_and_the_reply_resumes() -> None:
    sink = MemorySink()
    sink.user("set it up")
    provider = ScriptedProvider([reply(tool_calls=[call("ask_user", "q1", question="Which?")])])
    outcome = await _loop(provider, sink, ToolRegistry([AskUserTool()]), input_timeout=0.05
                          ).run(asyncio.Event())
    assert outcome.status == "awaiting_input"

    sink.user("the second one")
    provider2 = ScriptedProvider([reply("ok")])
    await _loop(provider2, sink, ToolRegistry([AskUserTool()])).run(asyncio.Event())
    assert sink.of_type("tool.result")[0].payload["output"] == ANSWERED
    assert len(sink.of_type("input.requested")) == 1  # not asked twice
