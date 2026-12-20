"""Phase 5: MCP tools, call_agent over A2A, and project-defined agents and skills."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from harness.a2a import A2AClient, reply_from
from harness.definitions import BUILTIN_AGENTS, AgentDefinition, Skill, load_workspace
from harness.netguard import BlockedURLError, check_url
from harness.permissions import PermissionPolicy
from harness.tools.agents import CallAgentTool, ExternalAgent
from harness.tools.base import ToolContext, ToolRegistry
from harness.tools.mcp import connect_mcp, mcp_status, mcp_tools
from mcp_manager import MCPManager, MCPServerConfig, MCPToolError, MCPToolInfo
from sandbox import ExecResult
from sandbox.memory import MemorySandbox

# A public address as an IP literal: the URL guard passes it without DNS, and
# httpx.MockTransport answers instead of the network.
AGENT_URL = "https://8.8.8.8/a2a"


def _ctx(http: httpx.AsyncClient | None = None) -> ToolContext:
    return ToolContext(session_id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4(),
                       http=http)


# ── MCP tools ─────────────────────────────────────────────────────────────────


class FakeConnection:
    def __init__(self, config: MCPServerConfig, tools: list[MCPToolInfo]) -> None:
        self.config = config
        self.tools = tools
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[MCPToolInfo]:
        return self.tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        self.calls.append((name, arguments))
        if name == "explode":
            raise MCPToolError("issue not found")
        return f"ran {name}"

    async def aclose(self) -> None:
        return None


async def _manager(tools: list[MCPToolInfo], server: str = "linear") -> MCPManager:
    async def connector(cfg: MCPServerConfig) -> FakeConnection:
        return FakeConnection(cfg, tools)

    manager = MCPManager([MCPServerConfig(id=server, url="https://x")], connector=connector)
    await manager.connect()
    return manager


def _info(name: str, *, read_only: bool = False) -> MCPToolInfo:
    return MCPToolInfo(name=name, description=f"{name} desc",
                       input_schema={"type": "object", "properties": {}}, read_only=read_only)


async def test_mcp_tools_are_namespaced_and_risk_follows_the_read_only_hint() -> None:
    manager = await _manager([_info("search_issues", read_only=True), _info("create_issue")])
    tools = {t.name: t for t in mcp_tools(manager)}
    assert set(tools) == {"linear__search_issues", "linear__create_issue"}

    search, create = tools["linear__search_issues"], tools["linear__create_issue"]
    assert search.risk == "read" and search.read_only
    assert create.risk == "external" and not create.read_only
    assert search.description.startswith("[MCP server linear]")

    policy = PermissionPolicy(mode="auto")
    assert policy.decide(search, {}).action == "allow"
    assert policy.decide(create, {}).action == "ask"
    assert PermissionPolicy(mode="plan").decide(create, {}).action == "deny"
    rules = PermissionPolicy.build("auto", [{"tool": "linear__*", "action": "allow"}])
    assert rules.decide(create, {}).action == "allow"


async def test_mcp_tool_names_are_made_safe_and_unique() -> None:
    manager = await _manager([_info("issues.search"), _info("issues/search"), _info("web_search")])
    names = {t.name for t in mcp_tools(manager, taken={"linear__web_search"})}
    assert names == {"linear__issues_search", "linear__issues_search_2", "linear__web_search_2"}


async def test_subagent_tool_lists_accept_globs() -> None:
    manager = await _manager([_info("search"), _info("create")])
    registry = ToolRegistry(mcp_tools(manager))
    assert set(registry.only(("linear__*",)).names()) == {"linear__search", "linear__create"}
    assert registry.only(("linear__search",)).names() == ["linear__search"]


async def test_mcp_tool_routes_to_the_server_and_reports_tool_errors() -> None:
    manager = await _manager([_info("issues.search"), _info("explode")])
    tools = {t.name: t for t in mcp_tools(manager)}
    ok = await tools["linear__issues_search"].run({"q": "bug"}, _ctx())
    assert ok.output == "ran issues.search" and not ok.is_error
    bad = await tools["linear__explode"].run({}, _ctx())
    assert bad.is_error and bad.output == "issue not found"


async def test_connect_mcp_refuses_private_addresses() -> None:
    manager = await connect_mcp([MCPServerConfig(id="local", url="http://127.0.0.1:9000/mcp")])
    [status] = mcp_status(manager)
    assert status["connected"] is False and "non-public" in status["error"]
    assert mcp_tools(manager) == []


async def test_check_url_allow_private_still_checks_the_scheme() -> None:
    await check_url("http://localhost:9000/mcp", allow_private=True)
    with pytest.raises(BlockedURLError):
        await check_url("file:///etc/passwd", allow_private=True)


# ── call_agent (A2A) ──────────────────────────────────────────────────────────


def _task(state: str, text: str = "", *, task_id: str = "t1") -> dict[str, Any]:
    result: dict[str, Any] = {"kind": "task", "id": task_id, "contextId": "c1",
                              "status": {"state": state}}
    if text:
        result["artifacts"] = [{"parts": [{"kind": "text", "text": text}]}]
    return result


def _transport(results: list[dict[str, Any]], seen: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({"body": body, "headers": dict(request.headers)})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"],
                                         "result": results.pop(0)})

    return httpx.MockTransport(handler)


async def test_a2a_client_polls_until_the_task_finishes() -> None:
    seen: list[dict[str, Any]] = []
    http = httpx.AsyncClient(transport=_transport(
        [_task("submitted"), _task("working"), _task("completed", "42")], seen
    ))
    client = A2AClient(AGENT_URL, http, headers={"X-Api-Key": "k"}, poll_seconds=0)
    reply = await client.send("what is 6*7?", context_id="c1")
    assert (reply.state, reply.text, reply.context_id) == ("completed", "42", "c1")
    assert [s["body"]["method"] for s in seen] == ["message/send", "tasks/get", "tasks/get"]
    first = seen[0]["body"]["params"]["message"]
    assert first["parts"] == [{"kind": "text", "text": "what is 6*7?"}]
    assert first["contextId"] == "c1"
    assert seen[0]["headers"]["x-api-key"] == "k"


def test_reply_from_reads_messages_old_parts_and_history() -> None:
    msg = reply_from({"kind": "message", "parts": [{"type": "text", "text": "hi"}],
                      "contextId": "c"})
    assert (msg.state, msg.text) == ("message", "hi")
    paused = reply_from({"id": "t", "status": {"state": "input-required", "message": {
        "role": "agent", "parts": [{"kind": "text", "text": "Which account?"}]}}})
    assert (paused.state, paused.text, paused.task_id) == ("input-required", "Which account?", "t")
    hist = reply_from({"id": "t", "status": {"state": "completed"},
                       "history": [{"role": "agent", "parts": [{"text": "from history"}]}]})
    assert hist.text == "from history"


def _call_agent(**kw: Any) -> CallAgentTool:
    agents = {"billing": ExternalAgent("billing", AGENT_URL, "Billing questions",
                                       {"Authorization": "Bearer s"})}
    return CallAgentTool(agents, **kw)


async def test_call_agent_returns_the_reply_with_ids_to_continue() -> None:
    seen: list[dict[str, Any]] = []
    http = httpx.AsyncClient(transport=_transport([_task("input-required", "Which month?")],
                                                  seen))
    tool = _call_agent()
    result = await tool.run({"agent": "billing", "message": "my invoice"}, _ctx(http))
    assert not result.is_error
    assert "State: input-required" in result.output and "task_id: t1" in result.output
    assert "context_id: c1" in result.output and "Which month?" in result.output
    assert seen[0]["headers"]["authorization"] == "Bearer s"


async def test_call_agent_is_external_and_reports_failures() -> None:
    tool = _call_agent()
    assert tool.risk == "external"
    assert PermissionPolicy(mode="auto").decide(tool, {"agent": "billing"}).action == "ask"

    http = httpx.AsyncClient(transport=_transport([_task("failed", "quota exceeded")], []))
    result = await tool.run({"agent": "billing", "message": "x"}, _ctx(http))
    assert result.is_error and "quota exceeded" in result.output

    unknown = await tool.run({"agent": "nope", "message": "x"}, _ctx(http))
    assert unknown.is_error and "billing" in unknown.output


async def test_call_agent_refuses_private_addresses_and_rpc_errors() -> None:
    private = CallAgentTool({"lan": ExternalAgent("lan", "http://10.0.0.5/a2a")})
    blocked = await private.run({"agent": "lan", "message": "x"}, _ctx())
    assert blocked.is_error and blocked.output.startswith("Blocked:")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1,
                                         "error": {"code": -32601, "message": "no such method"}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await _call_agent().run({"agent": "billing", "message": "x"}, _ctx(http))
    assert result.is_error and "no such method" in result.output


async def test_call_agent_does_not_follow_redirects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "http://169.254.169.254/"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await _call_agent().run({"agent": "billing", "message": "x"}, _ctx(http))
    assert result.is_error and "redirect" in result.output


# ── project definitions ───────────────────────────────────────────────────────

REPO_AGENT = """---
name: planner
description: The repo's planner
---
Plan from the repo.
"""


async def test_project_definitions_override_builtins_and_repo_files_override_both() -> None:
    project_agents = [
        AgentDefinition(name="planner", description="project planner", prompt="Plan."),
        AgentDefinition(name="reviewer", description="project reviewer", prompt="Review."),
    ]
    skills = [Skill(name="notes", description="Release notes", body="Group by area.")]

    no_repo = await load_workspace(None, agents=project_agents, skills=skills)
    assert no_repo.agents["reviewer"].description == "project reviewer"
    assert no_repo.agents["explore"] is BUILTIN_AGENTS["explore"]
    assert no_repo.skills["notes"].body == "Group by area."

    def ls(argv: list[str], cwd: str) -> ExecResult:  # the loader's `for f in <glob>`
        hit = "agents/*.md" in argv[-1]
        return ExecResult(0, stdout=".agentharness/agents/planner.md\n" if hit else "")

    box = MemorySandbox(
        files={"/workspace/.agentharness/agents/planner.md": REPO_AGENT.encode()}, on_exec=ls
    )
    with_repo = await load_workspace(box, agents=project_agents, skills=skills)
    assert with_repo.agents["planner"].description == "The repo's planner"
    assert with_repo.agents["reviewer"].description == "project reviewer"
