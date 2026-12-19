"""The agent loop against a scripted provider and an in-memory log."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from harness.loop import CANCELLED, INTERRUPTED, AgentLoop, LoopLimits
from harness.testing import MemorySink, ScriptedProvider, call, reply
from harness.tools.base import Tool, ToolContext, ToolRegistry, ToolResult


class Recorder(Tool):
    """A tool that logs start/end so tests can see ordering and overlap."""

    parameters = {"type": "object", "properties": {"n": {"type": "integer"}}}

    def __init__(self, name: str, log: list[str], *, read_only: bool, delay: float = 0.01,
                 fail: bool = False) -> None:
        self.name = name
        self.description = name
        self.read_only = read_only
        self.log = log
        self.delay = delay
        self.fail = fail

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        n = args.get("n")
        self.log.append(f"start {self.name}{n}")
        await asyncio.sleep(self.delay)
        self.log.append(f"end {self.name}{n}")
        if self.fail:
            raise RuntimeError("kaput")
        return ToolResult(f"{self.name}{n} ok")


def _ctx() -> ToolContext:
    return ToolContext(session_id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4())


def _loop(provider, sink, tools=None, **kw) -> AgentLoop:
    return AgentLoop(
        provider=provider,
        sink=sink,
        tools=tools or ToolRegistry(),
        tool_context=_ctx(),
        model="test/model",
        system_prompt="sys",
        history=list(sink.events),
        **kw,
    )


async def test_plain_answer_finishes_the_run() -> None:
    sink = MemorySink()
    sink.user("hi")
    outcome = await _loop(ScriptedProvider([reply("hello!")]), sink).run(asyncio.Event())

    assert outcome.status == "succeeded" and outcome.reason == "done"
    [msg] = sink.of_type("assistant.message")
    assert msg.payload["content"] == "hello!"
    assert sink.deltas == [{"text": "hello!"}]
    assert outcome.seen_seq == msg.seq


async def test_read_only_calls_run_in_parallel_mutating_in_order() -> None:
    log: list[str] = []
    tools = ToolRegistry([
        Recorder("r", log, read_only=True, delay=0.05),
        Recorder("w", log, read_only=False),
    ])
    sink = MemorySink()
    sink.user("go")
    provider = ScriptedProvider([
        reply(tool_calls=[call("r", n=1), call("r", n=2), call("w", n=3), call("w", n=4)]),
        reply("done"),
    ])
    await _loop(provider, sink, tools).run(asyncio.Event())

    # Both reads start before either ends; the writes never overlap.
    assert log[:2] == ["start r1", "start r2"]
    assert log[4:] == ["start w3", "end w3", "start w4", "end w4"]
    results = sink.of_type("tool.result")
    assert [r.payload["output"] for r in results] == ["r1 ok", "r2 ok", "w3 ok", "w4 ok"]
    # The second model call saw every result, in call order.
    tool_msgs = [m for m in provider.requests[1].messages if m["role"] == "tool"]
    assert len(tool_msgs) == 4


async def test_tool_errors_and_unknown_tools_become_results() -> None:
    log: list[str] = []
    tools = ToolRegistry([Recorder("bad", log, read_only=True, fail=True)])
    sink = MemorySink()
    sink.user("go")
    provider = ScriptedProvider([
        reply(tool_calls=[call("bad"), call("nope"), call("bad", arguments_are="fine")]),
        reply("ok"),
    ])
    provider.steps[0].tool_calls[2].arguments = "not json"
    await _loop(provider, sink, tools).run(asyncio.Event())

    outputs = [r.payload for r in sink.of_type("tool.result")]
    assert all(o["is_error"] for o in outputs)
    assert "kaput" in outputs[0]["output"]
    assert "Unknown tool" in outputs[1]["output"]
    assert "Invalid arguments" in outputs[2]["output"]


async def test_user_message_mid_run_steers_the_next_step() -> None:
    sink = MemorySink()
    sink.user("first")
    log: list[str] = []
    tools = ToolRegistry([Recorder("r", log, read_only=True)])
    injected = False

    def inject(event) -> None:  # the "API" adds a message while a tool runs
        nonlocal injected
        if event.type == "assistant.message" and not injected:
            injected = True
            sink.user("actually, do B")

    sink.after_append = inject
    provider = ScriptedProvider([reply(tool_calls=[call("r", n=1)]), reply("did B")])
    await _loop(provider, sink, tools).run(asyncio.Event())

    second = provider.requests[1].messages
    # In the log the message sits between the tool call and its result; in the
    # context it must come after the result.
    assert [m["role"] for m in second] == ["system", "user", "assistant", "tool", "user"]
    assert "do B" in str(second[-1]["content"])
    assert sink.events[2].type == "user.message"  # seq order in the log


async def test_message_arriving_during_final_answer_gets_a_reply() -> None:
    sink = MemorySink()
    sink.user("q1")

    def inject(event) -> None:
        if event.type == "assistant.message" and event.payload["content"] == "a1":
            sink.user("q2")

    sink.after_append = inject
    provider = ScriptedProvider([reply("a1"), reply("a2")])
    outcome = await _loop(provider, sink).run(asyncio.Event())

    assert [m.payload["content"] for m in sink.of_type("assistant.message")] == ["a1", "a2"]
    assert outcome.seen_seq == sink.last_seq


async def test_cancel_during_streaming_keeps_partial_text() -> None:
    sink = MemorySink()
    sink.user("long task")
    provider = ScriptedProvider([], hang=True)
    cancel = asyncio.Event()
    loop = _loop(provider, sink)
    task = asyncio.create_task(loop.run(cancel))
    await provider.started.wait()
    await asyncio.sleep(0.01)
    cancel.set()
    outcome = await asyncio.wait_for(task, 2)

    assert outcome.status == "cancelled"
    [msg] = sink.of_type("assistant.message")
    assert msg.payload["content"] == "partial " and msg.payload["finish_reason"] == "cancelled"


async def test_cancel_between_tool_batches_answers_every_call() -> None:
    log: list[str] = []
    cancel = asyncio.Event()

    class Stopper(Recorder):
        async def run(self, args, ctx):  # type: ignore[no-untyped-def]
            cancel.set()
            return await super().run(args, ctx)

    tools = ToolRegistry([
        Stopper("w", log, read_only=False),
        Recorder("v", log, read_only=False),
    ])
    sink = MemorySink()
    sink.user("go")
    provider = ScriptedProvider([reply(tool_calls=[call("w", n=1), call("v", n=2)])])
    outcome = await _loop(provider, sink, tools).run(cancel)

    assert outcome.status == "cancelled"
    outputs = [r.payload["output"] for r in sink.of_type("tool.result")]
    assert outputs == ["w1 ok", CANCELLED]  # the second call never ran
    assert "start v2" not in log


async def test_resume_reruns_read_only_and_interrupts_mutating_calls() -> None:
    log: list[str] = []
    tools = ToolRegistry([
        Recorder("r", log, read_only=True),
        Recorder("w", log, read_only=False),
    ])
    sink = MemorySink()
    sink.user("go")
    sink.add("assistant.message", {
        "content": "",
        "tool_calls": [
            {"id": "c1", "name": "r", "arguments": '{"n": 1}'},
            {"id": "c2", "name": "w", "arguments": '{"n": 2}'},
            {"id": "c3", "name": "r", "arguments": '{"n": 3}'},
        ],
    })
    sink.add("tool.result", {"call_id": "c1", "name": "r", "output": "r1 ok", "is_error": False})
    # The runner died here. A new loop rebuilt from the log picks up.
    provider = ScriptedProvider([reply("recovered")])
    await _loop(provider, sink, tools).run(asyncio.Event())

    results = {r.payload["call_id"]: r.payload for r in sink.of_type("tool.result")}
    assert results["c2"]["output"] == INTERRUPTED and results["c2"]["is_error"]
    assert results["c3"]["output"] == "r3 ok"
    assert "start w2" not in log and "start r1" not in log  # c1 already had a result


async def test_turn_and_cost_limits_stop_the_run() -> None:
    log: list[str] = []
    tools = ToolRegistry([Recorder("r", log, read_only=True)])
    sink = MemorySink()
    sink.user("go")
    provider = ScriptedProvider([reply(tool_calls=[call("r", n=i)]) for i in range(5)])
    outcome = await _loop(provider, sink, tools, limits=LoopLimits(max_turns=2)).run(
        asyncio.Event())
    assert outcome.reason == "turn_limit" and outcome.turns == 2

    sink = MemorySink()
    sink.user("go")
    provider = ScriptedProvider([reply(tool_calls=[call("r", n=i)], cost=1.0) for i in range(5)])
    outcome = await _loop(provider, sink, tools, limits=LoopLimits(max_cost_usd=1.5)).run(
        asyncio.Event())
    assert outcome.reason == "cost_limit" and outcome.turns == 2


async def test_repeated_identical_calls_are_refused_then_stopped() -> None:
    log: list[str] = []
    tools = ToolRegistry([Recorder("r", log, read_only=True)])
    sink = MemorySink()
    sink.user("go")
    provider = ScriptedProvider([reply(tool_calls=[call("r", n=1)]) for _ in range(10)])
    outcome = await _loop(provider, sink, tools, limits=LoopLimits(max_repeats=3)).run(
        asyncio.Event())

    assert outcome.reason == "repeated_calls"
    outputs = [r.payload["output"] for r in sink.of_type("tool.result")]
    assert outputs[:2] == ["r1 ok", "r1 ok"]
    assert "3 turns in a row" in outputs[2]
    assert log.count("start r1") == 2


@pytest.mark.parametrize("vision", [True, False])
async def test_image_attachments_inline_only_for_vision_models(vision: bool) -> None:
    sink = MemorySink()
    sink.add("user.message", {
        "content": "what is this?",
        "attachments": [{"id": "a1", "filename": "x.png", "content_type": "image/png"}],
    })

    async def resolve(events):  # type: ignore[no-untyped-def]
        return {"a1": "data:image/png;base64,AAAA"}

    provider = ScriptedProvider([reply("a cat")])
    await _loop(provider, sink, resolve_images=resolve if vision else None).run(asyncio.Event())

    content = provider.requests[0].messages[1]["content"]
    if vision:
        assert content[1]["image_url"]["url"].startswith("data:image/png")
    else:
        assert isinstance(content, str) and "view_image" in content
