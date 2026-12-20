"""Built-in tools: web, knowledge base, images, the task list, and (in repo
sessions) the sandbox code tools, pull requests and ask_user. Projects add
MCP tools (harness.tools.mcp) and external agents (call_agent)."""

from harness.tools.agents import CallAgentTool, ExternalAgent, SkillTool, TaskTool
from harness.tools.base import (
    AttachmentData,
    AttachmentStore,
    GitService,
    KnowledgeBase,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from harness.tools.code import (
    AskUserTool,
    BashTool,
    CreatePullRequestTool,
    EditTool,
    GlobTool,
    GrepTool,
    ReadTool,
    WriteTool,
)
from harness.tools.mcp import MCPTool, connect_mcp, mcp_status, mcp_tools
from harness.tools.session import KnowledgeSearchTool, TodoWriteTool, ViewImageTool
from harness.tools.web import WebFetchTool, WebSearchTool


def default_tools(*, code: bool = False) -> ToolRegistry:
    """Every session gets web, knowledge, images, todos and ask_user; repo
    sessions (``code=True``) add the sandbox tools and create_pull_request."""
    tools: list[Tool] = []
    if code:
        tools += [
            BashTool(),
            ReadTool(),
            WriteTool(),
            EditTool(),
            GlobTool(),
            GrepTool(),
        ]
    tools += [
        WebSearchTool(),
        WebFetchTool(),
        KnowledgeSearchTool(),
        ViewImageTool(),
        TodoWriteTool(),
        AskUserTool(),
    ]
    if code:
        tools.append(CreatePullRequestTool())
    return ToolRegistry(tools)


__all__ = [
    "AskUserTool",
    "AttachmentData",
    "AttachmentStore",
    "BashTool",
    "CallAgentTool",
    "CreatePullRequestTool",
    "EditTool",
    "ExternalAgent",
    "GitService",
    "GlobTool",
    "GrepTool",
    "KnowledgeBase",
    "KnowledgeSearchTool",
    "MCPTool",
    "ReadTool",
    "SkillTool",
    "TaskTool",
    "TodoWriteTool",
    "Tool",
    "ToolContext",
    "ToolRegistry",
    "ToolResult",
    "ViewImageTool",
    "WebFetchTool",
    "WebSearchTool",
    "WriteTool",
    "connect_mcp",
    "default_tools",
    "mcp_status",
    "mcp_tools",
]
