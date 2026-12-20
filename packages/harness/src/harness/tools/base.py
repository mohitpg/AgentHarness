"""
Tool interface and the per-run context tools receive.

A tool declares a JSON-schema for its arguments and whether it is read-only.
Read-only tools run in parallel and are re-run after a crash; mutating tools
run one at a time, in order, and an interrupted one gets an "interrupted, check
state" result instead of being re-run.

Services a tool needs (search, the knowledge base, attachments, a model for
images, the session's sandbox and git) come in through `ToolContext`, so the
harness never imports the database or app settings.

`risk` drives permissions (harness.permissions): read, sandbox (changes only
the session's sandbox) or external (acts outside it).
"""

from __future__ import annotations

import fnmatch
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

import httpx
from sandbox import Sandbox

from harness.provider import ModelProvider
from harness.web import SearchClient

if TYPE_CHECKING:
    from harness.definitions import Skill
    from harness.subagents import SubagentRunner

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


class GitService(Protocol):
    """The session's branch, as the runner manages it."""

    async def create_pull_request(
        self, title: str, body: str, draft: bool
    ) -> dict[str, Any]: ...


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
    # The session's sandbox (repo sessions only) and its git branch.
    sandbox: Sandbox | None = None
    git: GitService | None = None
    # path → sha256 of the content the model last read or wrote, for the
    # stale-file check in write/edit. Not persisted: after a runner restart the
    # model reads a file again before changing it.
    file_hashes: dict[str, str] = field(default_factory=dict)
    # Appends a durable event to the session log (e.g. todo.updated).
    emit: Emit = _no_emit
    # Runs `task` calls (None: no subagents, e.g. inside a subagent).
    subagents: SubagentRunner | None = None
    # name → skill, for the `skill` tool.
    skills: dict[str, Skill] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)


class Tool(ABC):
    name: str
    description: str
    parameters: dict[str, Any]
    read_only: bool = True
    # read | sandbox | external; None → read if read_only, else sandbox.
    risk_level: str | None = None

    @property
    def risk(self) -> str:
        if self.risk_level:
            return self.risk_level
        return "read" if self.read_only else "sandbox"

    def subject(self, args: dict[str, Any]) -> str:
        """What permission patterns match against: the command, path or URL."""
        for key in ("command", "path", "file_path", "url", "pattern", "query"):
            value = args.get(key)
            if isinstance(value, str):
                return value
        return ""

    @abstractmethod
    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult: ...

    async def run_call(self, call_id: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """What the loop calls. Tools that need the call id (task) override this."""
        return await self.run(args, ctx)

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

    def without(self, *names: str) -> ToolRegistry:
        return ToolRegistry([t for n, t in self._tools.items() if n not in names])

    def only(self, names: tuple[str, ...]) -> ToolRegistry:
        """The tools named, where a name may be a glob (``linear__*``)."""
        return ToolRegistry([
            t for n, t in self._tools.items()
            if any(fnmatch.fnmatchcase(n, pattern) for pattern in names)
        ])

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
