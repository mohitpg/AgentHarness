"""Built-in tools. Web, knowledge base, images and the task list."""

from harness.tools.base import (
    AttachmentData,
    AttachmentStore,
    KnowledgeBase,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from harness.tools.session import KnowledgeSearchTool, TodoWriteTool, ViewImageTool
from harness.tools.web import WebFetchTool, WebSearchTool


def default_tools() -> ToolRegistry:
    return ToolRegistry(
        [
            WebSearchTool(),
            WebFetchTool(),
            KnowledgeSearchTool(),
            ViewImageTool(),
            TodoWriteTool(),
        ]
    )


__all__ = [
    "AttachmentData",
    "AttachmentStore",
    "KnowledgeBase",
    "KnowledgeSearchTool",
    "TodoWriteTool",
    "Tool",
    "ToolContext",
    "ToolRegistry",
    "ToolResult",
    "ViewImageTool",
    "WebFetchTool",
    "WebSearchTool",
    "default_tools",
]
