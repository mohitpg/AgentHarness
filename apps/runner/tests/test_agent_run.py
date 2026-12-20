"""Agent runs end to end against real Postgres, with a scripted model."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from harness import StaticCatalog
from harness.testing import ScriptedProvider, call, reply
from sqlalchemy import update
from store import Lease, NullBus, Run, append_event, list_events
from store.models import AgentSession
from store.queue import claim, enqueue

from runner.agent import AgentRunner
from runner.config import RunnerSettings


async def _start(pg, tenant, text: str = "hello"):  # type: ignore[no-untyped-def]
    sid = await tenant.new_session(pg)
    async with pg() as db:
        await append_event(db, sid, "user.message", {"content": text, "attachments": []})
        run_id = await enqueue(db, "agent", session_id=sid, user_id=tenant.user_id,
                               project_id=tenant.project_id)
        await db.commit()
    return sid, run_id


async def _claim(pg, owner: str, run_id) -> Run:  # type: ignore[no-untyped-def]
    async with pg() as db:
        run = await claim(db, owner, ["agent"])
        await db.commit()
    assert run is not None and run.id == run_id
    return run


def _runner(pg, provider, bus=None) -> AgentRunner:  # type: ignore[no-untyped-def]
    return AgentRunner(RunnerSettings(serper_api_key=""), pg, bus or NullBus(), provider,
                       StaticCatalog(), httpx.AsyncClient())


async def _types(pg, sid) -> list[str]:  # type: ignore[no-untyped-def]
    async with pg() as db:
        return [e.type for e in await list_events(db, sid)]


async def test_a_run_answers_and_finishes(pg, tenant) -> None:
    sid, run_id = await _start(pg, tenant)
    run = await _claim(pg, "r1", run_id)
    bus = NullBus()
    provider = ScriptedProvider([
        reply(tool_calls=[call("todo_write", todos=[{"content": "x", "status": "completed"}])]),
        reply("hi there", cost=0.01),
    ])
    await _runner(pg, provider, bus).run(run, Lease(run.id, "r1", run.attempt), asyncio.Event())

    assert await _types(pg, sid) == [
        "user.message", "run.started", "assistant.message", "todo.updated", "tool.result",
        "assistant.message", "run.finished",
    ]
    async with pg() as db:
        session = await db.get(AgentSession, sid)
        assert session.status == "idle" and session.output_tokens == 10
        assert float(session.cost_usd) == pytest.approx(0.01)
        assert (await db.get(Run, run_id)).status == "succeeded"
    # Every durable event was published, plus the live deltas.
    assert any(e.type == "assistant.delta" for e in bus.published)
    assert [e.seq for e in bus.published if e.seq] == list(range(2, 8))


async def test_another_runner_finishes_a_crashed_run(pg, tenant) -> None:
    sid, run_id = await _start(pg, tenant)
    run = await _claim(pg, "dead", run_id)
    # runner "dead" got as far as the model asking for a tool, then died.
    async with pg() as db:
        await append_event(db, sid, "assistant.message", {
            "content": "", "tool_calls": [
                {"id": "c1", "name": "todo_write",
                 "arguments": '{"todos": [{"content": "a", "status": "pending"}]}'}],
        }, run_id=run.id, lease=Lease(run.id, "dead", run.attempt))
        await db.execute(update(Run).where(Run.id == run_id)
                         .values(lease_expires_at=Run.created_at))
        await db.commit()

    run2 = await _claim(pg, "alive", run_id)
    provider = ScriptedProvider([reply("all done")])
    await _runner(pg, provider).run(run2, Lease(run2.id, "alive", run2.attempt), asyncio.Event())

    types = await _types(pg, sid)
    assert types[-4:] == ["todo.updated", "tool.result", "assistant.message", "run.finished"]
    # The model's context on the new runner includes the re-run tool result.
    assert [m["role"] for m in provider.requests[0].messages] == [
        "system", "user", "assistant", "tool"]


async def test_stop_cancels_the_run(pg, tenant) -> None:
    sid, run_id = await _start(pg, tenant)
    run = await _claim(pg, "r", run_id)
    provider = ScriptedProvider([], hang=True)
    cancel = asyncio.Event()
    task = asyncio.create_task(
        _runner(pg, provider).run(run, Lease(run.id, "r", run.attempt), cancel))
    await provider.started.wait()
    cancel.set()
    await asyncio.wait_for(task, 5)

    async with pg() as db:
        events = await list_events(db, sid)
        assert events[-1].type == "run.finished"
        assert events[-1].payload["status"] == "cancelled"
        assert (await db.get(Run, run_id)).status == "cancelled"


async def test_project_extensions_reach_the_run(pg, tenant) -> None:
    from store import A2AAgent, Definition, McpServer, encrypt_headers

    async with pg() as db:
        owner = {"user_id": tenant.user_id, "project_id": tenant.project_id}
        db.add(Definition(kind="skill", name="release-notes", description="Write release notes",
                          body="Group changes by area.", **owner))
        db.add(Definition(kind="agent", name="planner", description="Plans work",
                          body="You plan.", config={"tools": ["read"], "max_turns": 5},
                          **owner))
        db.add(Definition(kind="skill", name="off", description="Disabled", body="x",
                          enabled=False, **owner))
        db.add(A2AAgent(name="billing", url="https://agents.example.com/a2a",
                        description="Answers billing questions", **owner))
        # Encrypted with a key the runner doesn't have: reported, not fatal.
        db.add(McpServer(name="linear", url="https://mcp.example.com/mcp",
                         headers_encrypted=encrypt_headers("other-key", {"Authorization": "x"}),
                         header_names=["Authorization"], **owner))
        await db.commit()

    sid, run_id = await _start(pg, tenant)
    run = await _claim(pg, "r1", run_id)
    provider = ScriptedProvider([reply("done")])
    runner = AgentRunner(RunnerSettings(serper_api_key="", credentials_key="the-runner-key"),
                         pg, NullBus(), provider, StaticCatalog(), httpx.AsyncClient())
    await runner.run(run, Lease(run.id, "r1", run.attempt), asyncio.Event())

    offered = {t["function"]["name"]: t for t in provider.requests[0].tools}
    assert "call_agent" in offered and "billing" in str(offered["call_agent"])
    assert offered["skill"]["function"]["parameters"]["properties"]["name"]["enum"] == [
        "release-notes"
    ]
    assert "planner" in offered["task"]["function"]["parameters"]["properties"]["agent"]["enum"]
    async with pg() as db:
        [status] = [e for e in await list_events(db, sid) if e.type == "mcp.status"]
    [server] = status.payload["servers"]
    assert server["name"] == "linear" and not server["connected"]
    assert "CREDENTIALS_KEY" in server["error"]
