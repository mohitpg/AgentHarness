"""agentharness-harness: the agent loop, model providers, context and tools.

No database or app settings here: the runner supplies an `EventSink` (the
session log, written under the run's lease), the services tools need, and the
project's extensions (MCP servers, external agents, custom definitions).
"""

from harness.a2a import A2AClient, A2AError, A2AReply
from harness.catalog import ModelCatalog, ModelInfo, StaticCatalog
from harness.context import build_messages, pending_tool_calls
from harness.definitions import (
    BUILTIN_AGENTS,
    AgentDefinition,
    Hooks,
    Skill,
    Workspace,
    load_workspace,
)
from harness.loop import AgentLoop, EventSink, LoopLimits, LoopOutcome, Parked
from harness.permissions import PermissionPolicy, PermissionRule
from harness.provider import (
    Delta,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    OpenRouterProvider,
    ProviderError,
    ToolCall,
    Usage,
)
from harness.prompts import subagent_context, system_prompt
from harness.subagents import SubagentRunner
from harness.tools import (
    CallAgentTool,
    ExternalAgent,
    GitService,
    MCPTool,
    SkillTool,
    TaskTool,
    ToolContext,
    ToolRegistry,
    connect_mcp,
    default_tools,
    mcp_status,
    mcp_tools,
)

__all__ = [
    "BUILTIN_AGENTS",
    "A2AClient",
    "A2AError",
    "A2AReply",
    "AgentDefinition",
    "AgentLoop",
    "CallAgentTool",
    "Delta",
    "EventSink",
    "ExternalAgent",
    "GitService",
    "Hooks",
    "LoopLimits",
    "LoopOutcome",
    "MCPTool",
    "ModelCatalog",
    "ModelInfo",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "OpenRouterProvider",
    "Parked",
    "PermissionPolicy",
    "PermissionRule",
    "ProviderError",
    "Skill",
    "SkillTool",
    "StaticCatalog",
    "SubagentRunner",
    "TaskTool",
    "ToolCall",
    "ToolContext",
    "ToolRegistry",
    "Usage",
    "Workspace",
    "build_messages",
    "connect_mcp",
    "default_tools",
    "load_workspace",
    "mcp_status",
    "mcp_tools",
    "pending_tool_calls",
    "subagent_context",
    "system_prompt",
]
