"""task (run a subagent) and skill (load a skill's instructions)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from harness.tools.base import Tool, ToolContext, ToolResult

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
