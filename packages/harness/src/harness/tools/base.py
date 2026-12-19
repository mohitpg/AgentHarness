"""
Tool interface and the per-run context tools receive.

A tool declares a JSON-schema for its arguments and whether it is read-only.
Read-only tools run in parallel and are re-run after a crash; mutating tools
run one at a time, in order, and an interrupted one gets an "interrupted, check
state" result instead of being re-run.

Services a tool needs (search, the knowledge base, attachments, a model for
images) come in through `ToolContext`, so the harness never imports the
database or app settings.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from harness.provider import ModelProvider
from harness.web import SearchClient

MAX_OUTPUT_CHARS = 100_000  # stored in the event; the context truncates further


@dataclass
class ToolResult:
    output: str
    is_error: bool = False


class KnowledgeHit(Protocol):
    filename: str
    chunk_index: int
    content: str
    score: float


class KnowledgeBase(Protocol):
    async def search(self, query: str, top_k: int) -> list[KnowledgeHit]: ...


@dataclass(frozen=True)
class AttachmentData:
    id: str
    filename: str
    content_type: str
    data: bytes


class AttachmentStore(Protocol):
    async def load(self, attachment_id: str) -> AttachmentData | None: ...


Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


async def _no_emit(type: str, payload: dict[str, Any]) -> None:
    return None


@dataclass
class ToolContext:
    session_id: uuid.UUID
    user_id: uuid.UUID
    project_id: uuid.UUID
    provider: ModelProvider | None = None
    vision_model: str | None = None
    http: httpx.AsyncClient | None = None
    search: SearchClient | None = None
    knowledge: KnowledgeBase | None = None
    attachments: AttachmentStore | None = None
    # Appends a durable event to the session log (e.g. todo.updated).
    emit: Emit = _no_emit
    extras: dict[str, Any] = field(default_factory=dict)


class Tool(ABC):
    name: str
    description: str
    parameters: dict[str, Any]
    read_only: bool = True

    @abstractmethod
    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult: ...

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools or []:
            self.add(tool)

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self._tools.values()]

    def __len__(self) -> int:
        return len(self._tools)


def clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n\n[… output truncated: {len(text) - limit} more characters]"
