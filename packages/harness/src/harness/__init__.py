"""agentharness-harness: the agent loop, model providers, context and tools.

No database or app settings here: the runner supplies an `EventSink` (the
session log, written under the run's lease) and the services tools need.
"""

from harness.catalog import ModelCatalog, ModelInfo, StaticCatalog
from harness.context import build_messages, pending_tool_calls
from harness.definitions import AgentDefinition, Hooks, Skill, Workspace, load_workspace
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
    GitService,
    SkillTool,
    TaskTool,
    ToolContext,
    ToolRegistry,
    default_tools,
)

__all__ = [
    "AgentDefinition",
    "AgentLoop",
    "Delta",
    "EventSink",
    "GitService",
    "Hooks",
    "LoopLimits",
    "LoopOutcome",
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
    "default_tools",
    "load_workspace",
    "pending_tool_calls",
    "subagent_context",
    "system_prompt",
]
