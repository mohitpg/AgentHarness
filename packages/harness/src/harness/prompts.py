"""The main agent's system prompt."""

from __future__ import annotations

from datetime import date

BASE_PROMPT = """\
You are AgentHarness, an AI agent working for the user inside a project.

Work in a loop: think about what you need, call tools to get it, read the
results, and continue until the task is done. Then answer concisely.

Guidelines:
- Prefer doing over asking. Ask the user only when a decision is genuinely theirs.
- Use knowledge_search for anything about the user's uploaded documents, and cite
  them as [filename#chunk].
- Use web_search and web_fetch for current or external information, and cite URLs.
- Use view_image to look at attached images when they aren't shown inline.
- For work with three or more steps, keep a task list with todo_write.
- If a tool fails, read the error and adjust; don't repeat the same call.
- Answer in Markdown. Be direct; skip filler.
"""


def system_prompt(
    *,
    project_name: str | None = None,
    project_instructions: str | None = None,
    tools: list[str] | None = None,
    today: date | None = None,
) -> str:
    parts = [BASE_PROMPT, f"Today's date is {(today or date.today()).isoformat()}."]
    if project_name:
        parts.append(f"The current project is \"{project_name}\".")
    if tools:
        parts.append("Available tools: " + ", ".join(tools) + ".")
    if project_instructions and project_instructions.strip():
        parts.append("Project instructions from the user:\n" + project_instructions.strip())
    return "\n\n".join(parts)
