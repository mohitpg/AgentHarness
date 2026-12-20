"""task (run a subagent), skill (load a skill's instructions) and call_agent
(talk to an external agent over A2A)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

from harness.a2a import PAUSED_STATES, A2AClient, A2AError
from harness.netguard import BlockedURLError
from harness.tools.base import Tool, ToolContext, ToolResult, clip

if TYPE_CHECKING:
    from harness.definitions import AgentDefinition, Skill


class TaskTool(Tool):
    name = "task"
    # A child rebuilds from its own events, so re-running an unanswered call
    # after a crash resumes it: read-only for the loop, which also lets several
    # task calls in one turn run in parallel. The child's own tool calls go
    # through the permission policy.
    read_only = True
    risk_level = "read"

    def __init__(self, agents: dict[str, AgentDefinition]) -> None:
        listing = "\n".join(f"- {a.name}: {a.description}" for a in agents.values())
        self.description = (
            "Hand a self-contained task to a subagent. It works with its own context and "
            "tools and returns only its final report, which keeps your context small. Give "
            "it everything it needs in prompt: it can't see this conversation. Call task "
            "several times in one turn to run subagents in parallel.\n\n"
            f"Subagents:\n{listing}"
        )
        self.parameters = {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "enum": sorted(agents)},
                "description": {"type": "string", "description": "A 3-6 word label."},
                "prompt": {"type": "string", "description": "The full task."},
            },
            "required": ["agent", "description", "prompt"],
            "additionalProperties": False,
        }

    def subject(self, args: dict[str, Any]) -> str:
        return str(args.get("agent") or "")

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult("task must be run by the agent loop.", True)

    async def run_call(self, call_id: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.subagents is None:
            return ToolResult("Subagents are not available here.", True)
        return await ctx.subagents.run(
            call_id,
            str(args.get("agent") or ""),
            str(args.get("description") or ""),
            str(args.get("prompt") or ""),
        )


class SkillTool(Tool):
    name = "skill"
    read_only = True

    def __init__(self, skills: dict[str, Skill]) -> None:
        self.description = (
            "Load a skill: instructions for a specific kind of task, defined by this project. "
            "Call it when a skill in the list in your instructions matches the task, then "
            "follow what it says."
        )
        self.parameters = {
            "type": "object",
            "properties": {"name": {"type": "string", "enum": sorted(skills)}},
            "required": ["name"],
            "additionalProperties": False,
        }

    def subject(self, args: dict[str, Any]) -> str:
        return str(args.get("name") or "")

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = str(args.get("name") or "")
        skill = ctx.skills.get(name)
        if skill is None:
            return ToolResult(
                f"No skill named {name!r}. Available: {', '.join(sorted(ctx.skills))}.", True
            )
        return ToolResult(f"# Skill: {skill.name}\n\n{skill.body}")


@dataclass(frozen=True)
class ExternalAgent:
    """An A2A agent the project added in its settings."""

    name: str
    url: str
    description: str = ""
    headers: dict[str, str] = field(default_factory=dict)


class CallAgentTool(Tool):
    """Send a message to an external agent and return its reply.

    External: what the agent does with the message is outside the sandbox and
    outside this platform, so it asks before running in auto mode.
    """

    name = "call_agent"
    read_only = False
    risk_level = "external"

    def __init__(
        self,
        agents: dict[str, ExternalAgent],
        *,
        timeout: float = 300.0,
        allow_private: bool = False,
    ) -> None:
        self.agents = agents
        self.timeout = timeout
        self.allow_private = allow_private
        listing = "\n".join(
            f"- {a.name}: {a.description or '(no description)'}" for a in agents.values()
        )
        self.description = (
            "Send a message to an external agent (over the A2A protocol) and get its reply. "
            "It can't see this conversation, so include everything it needs. To continue a "
            "conversation with it, or answer a question it asked, pass the context_id (and "
            "task_id, if it gave one) from its last reply.\n\n"
            f"Agents:\n{listing}"
        )
        self.parameters = {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "enum": sorted(agents)},
                "message": {"type": "string", "description": "What to send."},
                "context_id": {"type": "string"},
                "task_id": {"type": "string"},
            },
            "required": ["agent", "message"],
            "additionalProperties": False,
        }

    def subject(self, args: dict[str, Any]) -> str:
        return str(args.get("agent") or "")

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = str(args.get("agent") or "")
        agent = self.agents.get(name)
        if agent is None:
            return ToolResult(
                f"No agent named {name!r}. Available: {', '.join(sorted(self.agents))}.", True
            )
        message = str(args.get("message") or "").strip()
        if not message:
            return ToolResult("message is required", True)
        http = ctx.http or httpx.AsyncClient(timeout=60)
        client = A2AClient(agent.url, http, headers=agent.headers,
                           allow_private=self.allow_private)
        try:
            reply = await client.send(
                message,
                context_id=str(args.get("context_id") or "") or None,
                task_id=str(args.get("task_id") or "") or None,
                timeout=self.timeout,
            )
        except BlockedURLError as exc:
            return ToolResult(f"Blocked: {exc}", True)
        except httpx.HTTPStatusError as exc:
            return ToolResult(f"{name} answered HTTP {exc.response.status_code}.", True)
        except (httpx.HTTPError, A2AError, ValueError) as exc:
            return ToolResult(f"Calling {name} failed: {exc}", True)
        finally:
            if ctx.http is None:
                await http.aclose()

        lines = [f"Agent: {name}", f"State: {reply.state}"]
        if reply.context_id:
            lines.append(f"context_id: {reply.context_id}")
        if reply.task_id and reply.state in PAUSED_STATES:
            lines.append(f"task_id: {reply.task_id}")
        if reply.state in PAUSED_STATES:
            lines.append("The agent is waiting for an answer; call it again with these ids.")
        body = reply.text or "(the agent returned no text)"
        failed = reply.state in ("failed", "rejected", "canceled")
        return ToolResult(clip("\n".join(lines) + "\n\n" + body), failed)
