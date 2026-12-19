"""Context rebuild from events, reasoning merge, cache breakpoints, tools."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import httpx
from openai import BadRequestError

from harness.context import build_messages, pending_tool_calls
from harness.provider import (
    _status_error_text,
    apply_cache_breakpoints,
    merge_reasoning_details,
)
from harness.testing import MemorySink
from harness.tools import KnowledgeSearchTool, TodoWriteTool, ToolContext, WebFetchTool


def test_build_messages_round_trips_tool_calls_and_reasoning() -> None:
    sink = MemorySink()
    sink.user("hi")
    details = [{"type": "reasoning.encrypted", "data": "abc", "index": 0}]
    sink.add("assistant.message", {
        "content": "",
        "tool_calls": [{"id": "c1", "name": "web_search", "arguments": '{"query":"x"}'}],
        "reasoning_details": details,
    })
    sink.add("tool.result", {"call_id": "c1", "name": "web_search", "output": "res"})
    sink.add("todo.updated", {"todos": []})  # not part of the model's context
    sink.add("assistant.message", {"content": "", "tool_calls": []}, agent_id="sub1")

    msgs = build_messages("sys", sink.events)
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool"]
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "web_search"
    assert msgs[2]["reasoning_details"] == details
    assert msgs[3] == {"role": "tool", "tool_call_id": "c1", "content": "res"}


def test_consecutive_user_messages_merge() -> None:
    sink = MemorySink()
    sink.user("one")
    sink.user("two")
    msgs = build_messages("sys", sink.events)
    assert len(msgs) == 2
    assert [p["text"] for p in msgs[1]["content"]] == ["one", "two"]


def test_pending_tool_calls_only_for_the_last_unanswered_turn() -> None:
    sink = MemorySink()
    sink.user("go")
    sink.add("assistant.message", {"tool_calls": [{"id": "a", "name": "t", "arguments": "{}"},
                                                  {"id": "b", "name": "t", "arguments": "{}"}]})
    sink.add("tool.result", {"call_id": "a", "output": "ok"})
    assert [c.id for c in pending_tool_calls(sink.events)] == ["b"]
    sink.add("tool.result", {"call_id": "b", "output": "ok"})
    assert pending_tool_calls(sink.events) == []


def test_reasoning_fragments_merge_by_index() -> None:
    acc: list[dict] = []
    merge_reasoning_details(acc, [{"type": "reasoning.text", "text": "Let me ", "index": 0}])
    merge_reasoning_details(acc, [{"type": "reasoning.text", "text": "think", "index": 0,
                                   "signature": None}])
    merge_reasoning_details(acc, [{"type": "reasoning.text", "signature": "sig", "index": 0}])
    assert acc == [{"type": "reasoning.text", "text": "Let me think", "index": 0,
                    "signature": "sig"}]


def test_cache_breakpoints_only_for_anthropic() -> None:
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
    assert apply_cache_breakpoints("openai/gpt-5", msgs) is msgs
    marked = apply_cache_breakpoints("anthropic/claude-sonnet-5.5", msgs)
    assert marked[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert marked[1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert msgs[0]["content"] == "sys"  # input untouched


def _ctx(**kw) -> ToolContext:  # type: ignore[no-untyped-def]
    return ToolContext(session_id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4(),
                       **kw)


async def test_todo_write_emits_the_list() -> None:
    emitted: list[tuple[str, dict]] = []

    async def emit(type: str, payload: dict) -> None:
        emitted.append((type, payload))

    todos = [{"content": "a", "status": "completed"}, {"content": "b", "status": "pending"}]
    result = await TodoWriteTool().run({"todos": todos}, _ctx(emit=emit))
    assert not result.is_error and "1/2" in result.output
    assert emitted == [("todo.updated", {"todos": todos})]
    bad = await TodoWriteTool().run({"todos": [{"content": "x", "status": "?"}]}, _ctx())
    assert bad.is_error


async def test_knowledge_search_formats_citations() -> None:
    @dataclass
    class Hit:
        filename: str
        chunk_index: int
        content: str
        score: float

    class KB:
        async def search(self, query: str, top_k: int):  # type: ignore[no-untyped-def]
            return [Hit("notes.md", 3, "the answer", 0.91)]

    result = await KnowledgeSearchTool().run({"query": "q"}, _ctx(knowledge=KB()))
    assert result.output.startswith("[notes.md#3] (score 0.91)")


async def test_web_fetch_refuses_internal_urls() -> None:
    result = await WebFetchTool().run({"url": "http://169.254.169.254/"}, _ctx())
    assert result.is_error and result.output.startswith("Blocked")


def test_status_error_text_includes_upstream_reason() -> None:
    raw = '{"status":400,"title":"Bad Request","detail":"DEGRADED function cannot be invoked"}'
    body = {"message": "Provider returned error", "code": 400,
            "metadata": {"raw": raw, "provider_name": "Nvidia"}}
    request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    response = httpx.Response(400, request=request)
    exc = BadRequestError("Error code: 400 - Provider returned error", response=response, body=body)
    assert _status_error_text(exc) == (
        "400: Provider returned error (Nvidia): DEGRADED function cannot be invoked"
    )
