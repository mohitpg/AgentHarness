"""
Subagent and skill definitions, hooks, and the repo's own instructions.

Both subagents and skills are Markdown files with YAML frontmatter:

    ---
    name: reviewer
    description: Reviews a change for bugs.
    tools: [read, glob, grep, bash]     # agents only; omitted = all; globs ok (linear__*)
    model: anthropic/claude-sonnet-4    # agents only; omitted = the subagent model
    max_turns: 20                       # agents only
    ---
    You are a code reviewer. ...

The body is the subagent's system prompt, or the skill's instructions (which
the `skill` tool hands to the model on demand).

A project defines its own in its settings (the `definitions` table, same
fields), and a repo adds its own in `.agentharness/agents/*.md` and
`.agentharness/skills/*.md` (or `.agentharness/skills/<name>/SKILL.md`).
By name, a project definition replaces a built-in one, and a repo file
replaces both. Hooks live in
`.agentharness/hooks.json`:

    {"post_tool": [{"tools": ["edit", "write"], "command": "ruff format -q ."}],
     "stop": [{"command": "pytest -q"}]}

and run inside the sandbox. Instructions come from `AGENTS.md`, or
`CLAUDE.md` if there is none, at the repo root.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import yaml
from sandbox import Sandbox

logger = logging.getLogger(__name__)

CONFIG_DIR = ".agentharness"
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
MAX_INSTRUCTIONS_CHARS = 20_000
HOOK_TIMEOUT = 300.0
HOOK_OUTPUT_CHARS = 4_000


def parse_markdown(text: str, source: str) -> tuple[dict[str, Any], str]:
    """Split ``---\\n<yaml>\\n---\\n<body>`` into (metadata, body)."""
    stripped = text.lstrip("\ufeff").lstrip()
    if not stripped.startswith("---"):
        raise ValueError(f"{source}: missing YAML frontmatter (must start with '---')")
    _, _, rest = stripped.partition("\n")
    front, sep, body = rest.partition("\n---")
    if not sep:
        raise ValueError(f"{source}: unterminated frontmatter (no closing '---')")
    meta = yaml.safe_load(front) or {}
    if not isinstance(meta, dict):
        raise ValueError(f"{source}: frontmatter must be a mapping")
    return meta, body.partition("\n")[2].strip()


@dataclass(frozen=True)
class AgentDefinition:
    name: str
    description: str
    prompt: str
    tools: tuple[str, ...] | None = None  # None: every tool a subagent may have
    model: str | None = None
    max_turns: int = 25


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str


def _require(meta: dict[str, Any], body: str, source: str) -> tuple[str, str]:
    name = str(meta.get("name") or "").strip()
    description = str(meta.get("description") or "").strip()
    if not name or not description:
        raise ValueError(f"{source}: frontmatter needs name and description")
    if not body:
        raise ValueError(f"{source}: empty body")
    return name, description


def parse_agent(text: str, source: str) -> AgentDefinition:
    meta, body = parse_markdown(text, source)
    name, description = _require(meta, body, source)
    tools = meta.get("tools")
    if isinstance(tools, str):
        tools = [t.strip() for t in tools.split(",")]
    return AgentDefinition(
        name=name,
        description=description,
        prompt=body,
        tools=tuple(str(t) for t in tools if t) if tools else None,
        model=str(meta["model"]) if meta.get("model") else None,
        max_turns=int(meta.get("max_turns") or 25),
    )


def parse_skill(text: str, source: str) -> Skill:
    meta, body = parse_markdown(text, source)
    name, description = _require(meta, body, source)
    return Skill(name=name, description=description, body=body)


READ_TOOLS = ("read", "glob", "grep", "web_search", "web_fetch", "knowledge_search", "view_image")

BUILTIN_AGENTS: dict[str, AgentDefinition] = {
    a.name: a
    for a in (
        AgentDefinition(
            name="explore",
            description=(
                "Fast read-only search of the repository: finds files, code and how things "
                "are wired, and reports back with paths and line numbers."
            ),
            prompt=(
                "You are an exploration subagent. Search the repository with glob, grep and "
                "read to answer the question you were given. Don't change anything. Report "
                "what you found concisely, with file paths and line numbers, and say what "
                "you couldn't find."
            ),
            tools=READ_TOOLS,
            max_turns=20,
        ),
        AgentDefinition(
            name="general",
            description=(
                "A general-purpose agent with the same tools as you, for a self-contained "
                "piece of a larger task (a multi-step change, a search across many files)."
            ),
            prompt=(
                "You are a subagent handed one self-contained task by another agent. Do it "
                "completely with the tools you have, then reply with a concise report of "
                "what you did and found. Your reply is all the other agent will see."
            ),
            max_turns=30,
        ),
        AgentDefinition(
            name="researcher",
            description=(
                "Researches a question on the web and in the project's documents, and "
                "returns a sourced answer."
            ),
            prompt=(
                "You are a research subagent. Use web_search, web_fetch and knowledge_search "
                "to answer the question you were given. Check more than one source when it "
                "matters. Reply with a concise answer that cites URLs and [filename#chunk]."
            ),
            tools=("web_search", "web_fetch", "knowledge_search", "read"),
            max_turns=20,
        ),
        AgentDefinition(
            name="reviewer",
            description=(
                "Reviews a change in the repository for bugs, regressions and missing "
                "tests, without editing it."
            ),
            prompt=(
                "You are a code review subagent. Review the change you were pointed at (use "
                "`git diff` and `git log` with bash, and read the code around it). Look for "
                "real bugs, regressions, security problems and missing tests; skip style "
                "nits. Don't edit files. Reply with a ranked list of findings, each with "
                "file, line and why it's wrong, or say it looks correct."
            ),
            tools=("read", "glob", "grep", "bash"),
            max_turns=20,
        ),
    )
}


@dataclass(frozen=True)
class Hook:
    command: str
    tools: tuple[str, ...] = ()  # post_tool only; empty = every mutating tool


@dataclass
class Hooks:
    """Commands the repo asks to run in the sandbox after tools and before stopping."""

    sandbox: Sandbox | None = None
    post_tool: list[Hook] = field(default_factory=list)
    stop: list[Hook] = field(default_factory=list)

    def __bool__(self) -> bool:
        return self.sandbox is not None and bool(self.post_tool or self.stop)

    def without_stop(self) -> Hooks:
        return Hooks(sandbox=self.sandbox, post_tool=self.post_tool)

    async def after_tool(self, tool_name: str) -> str | None:
        """Run the post_tool hooks for a mutating tool; the output of failures, if any."""
        if self.sandbox is None:
            return None
        failures = []
        for hook in self.post_tool:
            if hook.tools and tool_name not in hook.tools:
                continue
            result = await self._run(hook)
            if result is not None:
                failures.append(result)
        if not failures:
            return None
        return "\n\n".join(
            f"[post_tool hook `{r['command']}` exited {r['exit_code']}]\n{r['output']}"
            for r in failures
        )

    async def before_stop(self) -> dict[str, Any] | None:
        """Run the stop hooks; the first failure as a hook.result payload, if any."""
        if self.sandbox is None:
            return None
        for hook in self.stop:
            result = await self._run(hook)
            if result is not None:
                return {"hook": "stop", **result}
        return None

    async def _run(self, hook: Hook) -> dict[str, Any] | None:
        assert self.sandbox is not None
        try:
            result = await self.sandbox.exec(hook.command, timeout=HOOK_TIMEOUT)
        except Exception as exc:  # the backend failed: report, don't break the run
            logger.warning("hook %r failed to run", hook.command, exc_info=True)
            return {"command": hook.command, "exit_code": -1, "output": str(exc)}
        if result.ok:
            return None
        output = result.output
        if len(output) > HOOK_OUTPUT_CHARS:
            output = "[…]\n" + output[-HOOK_OUTPUT_CHARS:]
        code = "timeout" if result.timed_out else result.exit_code
        return {"command": hook.command, "exit_code": code, "output": output}


def parse_hooks(text: str, sandbox: Sandbox | None) -> Hooks:
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("hooks.json must be an object")

    def hooks(key: str) -> list[Hook]:
        out = []
        for item in raw.get(key) or []:
            if isinstance(item, str):
                item = {"command": item}
            command = str(item.get("command") or "").strip()
            if command:
                out.append(Hook(command=command, tools=tuple(item.get("tools") or ())))
        return out

    return Hooks(sandbox=sandbox, post_tool=hooks("post_tool"), stop=hooks("stop"))


@dataclass
class Workspace:
    """What the repo itself contributes to a session."""

    instructions: str | None = None
    agents: dict[str, AgentDefinition] = field(default_factory=lambda: dict(BUILTIN_AGENTS))
    skills: dict[str, Skill] = field(default_factory=dict)
    hooks: Hooks = field(default_factory=Hooks)


async def _read_text(box: Sandbox, path: str) -> str | None:
    try:
        if not await box.exists(path):
            return None
        return (await box.read(path)).decode("utf-8", errors="replace")
    except Exception:
        logger.warning("could not read %s from the sandbox", path, exc_info=True)
        return None


async def _list(box: Sandbox, pattern: str) -> list[str]:
    """Paths matching a shell glob under /workspace (relative), sorted."""
    try:
        result = await box.exec(f"for f in {pattern}; do [ -f \"$f\" ] && echo \"$f\"; done")
    except Exception:
        logger.warning("could not list %s in the sandbox", pattern, exc_info=True)
        return []
    return sorted(line for line in result.stdout.splitlines() if line.strip())


async def load_workspace(
    box: Sandbox | None,
    *,
    agents: Iterable[AgentDefinition] = (),
    skills: Iterable[Skill] = (),
) -> Workspace:
    """The built-in agents, then the project's ``agents`` and ``skills`` (from
    its settings), then instructions, agents, skills and hooks from the repo in
    ``box``; a later one with the same name wins.

    A broken file is logged and skipped, never fatal.
    """
    ws = Workspace()
    for agent in agents:
        ws.agents[agent.name] = agent
    for skill in skills:
        ws.skills[skill.name] = skill
    if box is None:
        return ws
    for name in INSTRUCTION_FILES:
        text = await _read_text(box, name)
        if text and text.strip():
            ws.instructions = text.strip()[:MAX_INSTRUCTIONS_CHARS]
            break
    for path in await _list(box, f"{CONFIG_DIR}/agents/*.md"):
        text = await _read_text(box, path)
        try:
            if text is not None:
                agent = parse_agent(text, path)
                ws.agents[agent.name] = agent
        except ValueError as exc:
            logger.warning("skipping agent %s: %s", path, exc)
    for path in await _list(box, f"{CONFIG_DIR}/skills/*.md {CONFIG_DIR}/skills/*/SKILL.md"):
        text = await _read_text(box, path)
        try:
            if text is not None:
                skill = parse_skill(text, path)
                ws.skills[skill.name] = skill
        except ValueError as exc:
            logger.warning("skipping skill %s: %s", path, exc)
    hooks_text = await _read_text(box, f"{CONFIG_DIR}/hooks.json")
    ws.hooks = Hooks(sandbox=box)
    if hooks_text:
        try:
            ws.hooks = parse_hooks(hooks_text, box)
        except ValueError as exc:  # json.JSONDecodeError is a ValueError
            logger.warning("skipping hooks.json: %s", exc)
    return ws
