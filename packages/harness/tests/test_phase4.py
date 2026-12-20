"""Subagents (task), compaction, hooks and agent/skill definitions."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from harness.context import build_messages
from harness.definitions import BUILTIN_AGENTS, Hook, Hooks, parse_agent, parse_skill
from harness.loop import AgentLoop
from harness.permissions import PermissionPolicy
from harness.provider import ModelRequest
from harness.subagents import SubagentRunner
from harness.testing import MemorySink, ScriptedProvider, call, reply
from harness.tools.agents import SkillTool, TaskTool
from harness.tools.base import Tool, ToolContext, ToolRegistry, ToolResult
from sandbox import ExecResult
from sandbox.memory import MemorySandbox


def _ctx() -> ToolContext:
    return ToolContext(session_id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4())


def _setup(sink: MemorySink, child: Any) -> tuple[ToolRegistry, ToolContext, asyncio.Event]:
    tools = ToolRegistry([TaskTool(BUILTIN_AGENTS)])
    ctx = _ctx()
    cancel = asyncio.Event()
    ctx.subagents = SubagentRunner(
        provider=child, sink=sink, tools=tools, tool_context=ctx,
        policy=PermissionPolicy(mode="auto"), agents=BUILTIN_AGENTS, model="test/sub",
        cancel=cancel,
    )
    return tools, ctx, cancel


def _parent(provider, sink, tools, ctx, **kw) -> AgentLoop:
    return AgentLoop(
        provider=provider, sink=sink, tools=tools, tool_context=ctx, model="test/model",
        system_prompt="sys", history=list(sink.events), **kw,
    )


def _task(call_id: str, prompt: str = "find the bug in a.py"):
    return call("task", call_id, agent="general", description="look", prompt=prompt)


async def test_task_runs_a_subagent_and_returns_only_its_answer() -> None:
    sink = MemorySink()
    sink.user("find the bug")
    child = ScriptedProvider([reply("found it in a.py:3")])
    tools, ctx, cancel = _setup(sink, child)
    parent = ScriptedProvider([reply(tool_calls=[_task("c1")]), reply("done")])

    outcome = await _parent(parent, sink, tools, ctx).run(cancel)

    assert outcome.reason == "done"
    started = sink.of_type("subagent.started")
    assert [e.agent_id for e in started] == ["task:c1"]
    main_results = [e for e in sink.of_type("tool.result") if e.agent_id == "main"]
    assert main_results[0].payload["output"] == "found it in a.py:3"
    # The child saw only its own prompt, and no task tool.
    child_msgs = child.requests[0].messages
    assert [m["role"] for m in child_msgs] == ["system", "user"]
    assert child_msgs[1]["content"] == "find the bug in a.py"
    assert all(t["function"]["name"] != "task" for t in child.requests[0].tools)
    # The parent's context has the answer, not the child's events.
    parent_roles = [m["role"] for m in parent.requests[1].messages]
    assert parent_roles == ["system", "user", "assistant", "tool"]


async def test_task_calls_in_one_turn_run_in_parallel() -> None:
    class Overlap:
        def __init__(self) -> None:
            self.active = 0
            self.peak = 0

        async def stream(self, request: ModelRequest, on_delta=None):
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.05)
            self.active -= 1
            return reply("ok")

    sink = MemorySink()
    sink.user("go")
    child = Overlap()
    tools, ctx, cancel = _setup(sink, child)
    parent = ScriptedProvider([reply(tool_calls=[_task("a"), _task("b")]), reply("done")])

    await _parent(parent, sink, tools, ctx).run(cancel)

    assert child.peak == 2
    assert {e.agent_id for e in sink.of_type("subagent.started")} == {"task:a", "task:b"}


async def test_a_finished_subagent_is_not_rerun_after_a_crash() -> None:
    sink = MemorySink()
    sink.user("go")
    task = _task("c1")
    sink.add("assistant.message", {"content": "", "tool_calls": [task.to_dict()]})
    sink.add("subagent.started", {"agent": "general", "prompt": "x"}, agent_id="task:c1")
    sink.add("assistant.message", {"content": "the answer", "tool_calls": []},
             agent_id="task:c1")
    child = ScriptedProvider([])  # any call would fail
    tools, ctx, cancel = _setup(sink, child)

    await _parent(ScriptedProvider([reply("done")]), sink, tools, ctx).run(cancel)

    result = [e for e in sink.of_type("tool.result") if e.agent_id == "main"][0]
    assert result.payload["output"] == "the answer"
    assert child.requests == []


async def test_compaction_restarts_the_context_from_a_summary() -> None:
    sink = MemorySink()
    sink.user("x" * 10_000)
    provider = ScriptedProvider([reply("SUMMARY"), reply("ok")])
    loop = _parent(provider, sink, ToolRegistry(), _ctx(), context_window=2_000, max_tokens=100)

    await loop.run(asyncio.Event())

    compacted = sink.of_type("context.compacted")
    assert compacted[0].payload == {"summary": "SUMMARY", "through_seq": 1}
    after = provider.requests[1].messages
    assert len(after) == 2 and "SUMMARY" in after[1]["content"]
    assert "x" * 100 not in str(after)
    # Rebuilding from the log gives the same compacted context.
    rebuilt = build_messages("sys", sink.events)
    assert "SUMMARY" in rebuilt[1]["content"] and len(rebuilt) == 3  # + the reply


async def test_failing_stop_hook_is_handed_back_to_the_model() -> None:
    runs = []

    def on_exec(argv: list[str], cwd: str) -> ExecResult:
        runs.append(argv)
        return ExecResult(1, "1 test failed") if len(runs) == 1 else ExecResult(0)

    box = MemorySandbox(on_exec=on_exec)
    sink = MemorySink()
    sink.user("fix it")
    provider = ScriptedProvider([reply("done"), reply("fixed for real")])
    hooks = Hooks(sandbox=box, stop=[Hook("make test")])

    outcome = await _parent(provider, sink, ToolRegistry(), _ctx(), hooks=hooks).run(
        asyncio.Event())

    assert outcome.reason == "done"
    assert len(provider.requests) == 2
    assert sink.of_type("hook.result")[0].payload["exit_code"] == 1
    assert "1 test failed" in str(provider.requests[1].messages[-1]["content"])


async def test_failing_post_tool_hook_is_appended_to_the_result() -> None:
    class Write(Tool):
        name = "write"
        description = "w"
        parameters = {"type": "object", "properties": {}}
        read_only = False

        async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            return ToolResult("wrote it")

    box = MemorySandbox(on_exec=lambda argv, cwd: ExecResult(1, "E501 line too long"))
    sink = MemorySink()
    sink.user("go")
    hooks = Hooks(sandbox=box, post_tool=[Hook("ruff check .", tools=("write",))])
    provider = ScriptedProvider([reply(tool_calls=[call("write")]), reply("ok")])

    await _parent(provider, sink, ToolRegistry([Write()]), _ctx(), hooks=hooks).run(
        asyncio.Event())

    output = sink.of_type("tool.result")[0].payload["output"]
    assert output.startswith("wrote it") and "E501" in output


def test_agent_and_skill_files_parse() -> None:
    agent = parse_agent(
        "---\nname: tester\ndescription: Runs tests.\ntools: [bash, read]\nmax_turns: 5\n---\n"
        "Run the tests.\n",
        "tester.md",
    )
    assert agent.tools == ("bash", "read") and agent.max_turns == 5
    assert agent.prompt == "Run the tests."
    skill = parse_skill("---\nname: release\ndescription: Cut a release.\n---\nSteps…", "r.md")
    assert skill.body == "Steps…"
    with pytest.raises(ValueError):
        parse_agent("no frontmatter", "bad.md")


async def test_skill_tool_returns_the_skill_body() -> None:
    skill = parse_skill("---\nname: release\ndescription: Cut a release.\n---\nTag it.", "r.md")
    ctx = _ctx()
    ctx.skills = {"release": skill}
    result = await SkillTool(ctx.skills).run({"name": "release"}, ctx)
    assert "Tag it." in result.output and not result.is_error
