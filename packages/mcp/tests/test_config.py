"""Server config, exposure rules, and reading tool annotations."""

from __future__ import annotations

from types import SimpleNamespace

from mcp_manager.config import MCPServerConfig, MCPTransport
from mcp_manager.connection import _result_text, http_client, tool_info


def test_remote_http_is_the_default_transport():
    cfg = MCPServerConfig(id="linear", url="https://mcp.linear.app/mcp")
    assert cfg.transport == MCPTransport.HTTP


def test_allows_agent_empty_means_all():
    cfg = MCPServerConfig(id="git", allowed_agents=[])
    assert cfg.allows_agent("main")
    assert cfg.allows_agent("task:abc")


def test_allows_agent_respects_list():
    cfg = MCPServerConfig(id="git", allowed_agents=["main"])
    assert cfg.allows_agent("main")
    assert not cfg.allows_agent("task:abc")


def test_allows_tool_respects_allowlist():
    cfg = MCPServerConfig(id="fs", tool_allowlist=["read_file"])
    assert cfg.allows_tool("read_file")
    assert not cfg.allows_tool("write_file")


def test_config_round_trips_through_json():
    original = MCPServerConfig(
        id="github",
        url="https://api.githubcopilot.com/mcp/",
        headers={"Authorization": "Bearer x"},
        tool_allowlist=["search_issues"],
    )
    restored = MCPServerConfig.model_validate(original.model_dump(mode="json"))
    assert restored == original


async def test_http_client_sends_headers_and_never_follows_redirects():
    cfg = MCPServerConfig(id="x", url="https://example.com/mcp", headers={"X-Api-Key": "k"})
    async with http_client(cfg) as client:
        assert client.headers["X-Api-Key"] == "k"
        assert client.follow_redirects is False


def test_tool_info_reads_the_read_only_hint():
    def tool(annotations):
        return SimpleNamespace(name="t", description=None, inputSchema=None,
                               annotations=annotations)

    assert tool_info(tool(SimpleNamespace(readOnlyHint=True))).read_only is True
    assert tool_info(tool(SimpleNamespace(readOnlyHint=None))).read_only is False
    info = tool_info(tool(None))
    assert info.read_only is False
    assert info.input_schema == {"type": "object", "properties": {}}


def test_result_text_keeps_text_and_names_other_blocks():
    result = SimpleNamespace(content=[
        SimpleNamespace(type="text", text="hello"),
        SimpleNamespace(type="image", data="AAAA"),
    ])
    assert _result_text(result) == "hello\n[image content omitted]"
