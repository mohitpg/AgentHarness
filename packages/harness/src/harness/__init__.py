"""agentharness-harness: the agent loop, model providers, context and tools.

No database or app settings here: the runner supplies an `EventSink` (the
session log, written under the run's lease) and the services tools need.
"""

from harness.catalog import ModelCatalog, ModelInfo, StaticCatalog
from harness.context import build_messages, pending_tool_calls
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
from harness.prompts import system_prompt
from harness.tools import GitService, ToolContext, ToolRegistry, default_tools

__all__ = [
    "AgentLoop",
    "Delta",
    "EventSink",
    "GitService",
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
    "StaticCatalog",
    "ToolCall",
    "ToolContext",
    "ToolRegistry",
    "Usage",
    "build_messages",
    "default_tools",
    "pending_tool_calls",
    "system_prompt",
]
