"""System prompts: the main agent's, and the shared context subagents get.

Everything here is stable within a session (the repo's instructions and skills
are read once per run), so it forms the cacheable prefix.
"""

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
- Hand self-contained side work (broad searches, research, a review) to a
  subagent with task, so your own context stays focused. Run independent ones
  in parallel.
- Tools named <server>__<tool> come from the project's MCP servers, and
  call_agent reaches external agents: use them when the task needs those
  systems. Actions outside the sandbox may wait for the user's approval.
- If a tool fails, read the error and adjust; don't repeat the same call.
- Answer in Markdown. Be direct; skip filler.
"""

CODE_PROMPT = """You are working in a repository. It is cloned at /workspace in a sandbox that
belongs to this session, on the branch {branch} (based on {base}).

- Explore before changing: glob, grep and read. Read a file before editing it.
- Make focused edits with edit; use write for new files.
- Run the project's tests and linters with bash, and fix what you broke.
- Don't create commits for every step: the session branch is committed and
  pushed for you when the run ends. Never force-push or rewrite history.
- Open a pull request with create_pull_request only when the user asks for one
  or the task is clearly done and tested.
"""

PLAN_PROMPT = """Plan mode is on: you can only look (read-only tools). Investigate, then answer
with a concrete plan: the files to change and how. Don't try to edit or run
commands that change anything.
"""


def system_prompt(
    *,
    project_name: str | None = None,
    project_instructions: str | None = None,
    tools: list[str] | None = None,
    today: date | None = None,
    repo: str | None = None,
    branch: str | None = None,
    base_branch: str | None = None,
    permission_mode: str | None = None,
    repo_instructions: str | None = None,
    skills: list[tuple[str, str]] | None = None,
) -> str:
    parts = [BASE_PROMPT, f"Today's date is {(today or date.today()).isoformat()}."]
    if project_name:
        parts.append(f"The current project is \"{project_name}\".")
    if repo:
        parts.append(f"Repository: {repo}.")
        parts.append(
            CODE_PROMPT.format(branch=branch or "the session branch", base=base_branch or "main")
        )
    if permission_mode == "plan":
        parts.append(PLAN_PROMPT)
    if tools:
        parts.append("Available tools: " + ", ".join(tools) + ".")
    if skills:
        parts.append(
            "Skills (load one with the skill tool when it fits the task):\n"
            + "\n".join(f"- {name}: {description}" for name, description in skills)
        )
    if project_instructions and project_instructions.strip():
        parts.append("Project instructions from the user:\n" + project_instructions.strip())
    if repo_instructions:
        parts.append(_repo_instructions(repo_instructions))
    return "\n\n".join(parts)


def _repo_instructions(text: str) -> str:
    return "Instructions from the repository (AGENTS.md / CLAUDE.md):\n" + text


def subagent_context(
    *,
    today: date | None = None,
    repo: str | None = None,
    branch: str | None = None,
    project_instructions: str | None = None,
    repo_instructions: str | None = None,
    permission_mode: str | None = None,
) -> str:
    """Appended to every subagent's own prompt: where it is and the house rules."""
    parts = [f"Today's date is {(today or date.today()).isoformat()}."]
    if repo:
        parts.append(
            f"The repository {repo} is cloned at /workspace on the branch "
            f"{branch or 'of this session'}, shared with the agent that called you. Don't "
            "commit, push or open pull requests: that agent does."
        )
    if permission_mode == "plan":
        parts.append("Plan mode is on: only read-only tools will run.")
    if project_instructions and project_instructions.strip():
        parts.append("Project instructions from the user:\n" + project_instructions.strip())
    if repo_instructions:
        parts.append(_repo_instructions(repo_instructions))
    parts.append("Reply with your final report only; the calling agent sees nothing else.")
    return "\n\n".join(parts)
