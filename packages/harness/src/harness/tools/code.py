"""
Code tools over the session's sandbox: bash, read, write, edit, glob, grep,
plus create_pull_request (through the runner's git service) and ask_user (the
loop answers it from the user's next message).

Paths are relative to /workspace (the repo clone) unless absolute.

`write` and `edit` refuse to touch an existing file the model hasn't read in
this run, or that changed since it read it (a hook, a merge or a bash command
rewrote it), so the model never overwrites content it hasn't seen.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sandbox import resolve_path

from harness.tools.base import Tool, ToolContext, ToolResult

NO_SANDBOX = "This session has no sandbox (the project isn't linked to a repository)."
DEFAULT_BASH_TIMEOUT = 120
MAX_BASH_TIMEOUT = 600
READ_DEFAULT_LINES = 2000
READ_MAX_LINE_CHARS = 2000
LIST_LIMIT = 500
GREP_LIMIT = 300


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _path(args: dict[str, Any], key: str = "path") -> str:
    raw = args.get(key) or args.get("file_path")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{key} is required")
    return resolve_path(raw.strip())


def _decode(data: bytes, path: str) -> str:
    if b"\x00" in data[:8000]:
        raise ValueError(f"{path} looks like a binary file ({len(data)} bytes)")
    return data.decode("utf-8", "replace")


async def _current(ctx: ToolContext, path: str) -> bytes | None:
    assert ctx.sandbox is not None
    try:
        return await ctx.sandbox.read(path)
    except FileNotFoundError:
        return None


def _stale(ctx: ToolContext, path: str, current: bytes | None) -> str | None:
    """Why ``path`` can't be changed yet, or None."""
    if current is None:
        return None
    seen = ctx.file_hashes.get(path)
    if seen is None:
        return f"{path} exists and you haven't read it yet. Read it first, then change it."
    if seen != _hash(current):
        return f"{path} changed since you last read it. Read it again, then change it."
    return None


class BashTool(Tool):
    name = "bash"
    description = (
        "Run a shell command (bash) in the sandbox, in /workspace by default. Use it for "
        "builds, tests, git, package managers and anything else. Set background: true for "
        "servers or watchers; it returns a job_id, and calling bash with that job_id shows "
        "the job's latest output. Prefer read/edit/glob/grep for files."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout": {
                "type": "integer", "minimum": 1, "maximum": MAX_BASH_TIMEOUT,
                "description": f"Seconds (default {DEFAULT_BASH_TIMEOUT}).",
            },
            "cwd": {"type": "string", "description": "Working directory (default /workspace)."},
            "background": {"type": "boolean"},
            "job_id": {"type": "string", "description": "Show a background job's output."},
        },
        "additionalProperties": False,
    }
    read_only = False

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.sandbox is None:
            return ToolResult(NO_SANDBOX, True)
        job_id = args.get("job_id")
        if isinstance(job_id, str) and job_id.strip():
            text, running = await ctx.sandbox.background_output(job_id.strip())
            state = "still running" if running else "finished"
            return ToolResult(f"[job {job_id} {state}]\n{text}".rstrip())

        command = str(args.get("command") or "").strip()
        if not command:
            return ToolResult("command is required", True)
        cwd = str(args["cwd"]) if args.get("cwd") else None
        if args.get("background"):
            job = await ctx.sandbox.start_background(command, cwd=cwd)
            return ToolResult(
                f"Started in the background as job {job.id} (log {job.log_path}). "
                f'Call bash with {{"job_id": "{job.id}"}} to see its output.'
            )
        timeout = min(int(args.get("timeout") or DEFAULT_BASH_TIMEOUT), MAX_BASH_TIMEOUT)
        result = await ctx.sandbox.exec(command, cwd=cwd, timeout=timeout)
        text = result.output.rstrip()
        if result.timed_out:
            return ToolResult(f"{text}\n\n[timed out after {timeout}s]".strip(), True)
        footer = f"[exit code {result.exit_code}]"
        return ToolResult(f"{text}\n\n{footer}".strip(), result.exit_code != 0)


class ReadTool(Tool):
    name = "read"
    description = (
        "Read a text file from the sandbox, with line numbers. Use offset/limit (1-based "
        "lines) for large files. You must read a file before editing or overwriting it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "offset": {"type": "integer", "minimum": 1},
            "limit": {"type": "integer", "minimum": 1},
        },
        "required": ["path"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.sandbox is None:
            return ToolResult(NO_SANDBOX, True)
        path = _path(args)
        try:
            data = await ctx.sandbox.read(path)
        except FileNotFoundError:
            return ToolResult(f"{path} does not exist.", True)
        except IsADirectoryError:
            return ToolResult(f"{path} is a directory; use glob or bash ls.", True)
        text = _decode(data, path)
        ctx.file_hashes[path] = _hash(data)
        lines = text.splitlines()
        if not lines:
            return ToolResult(f"{path} is empty.")
        start = max(int(args.get("offset") or 1), 1)
        limit = int(args.get("limit") or READ_DEFAULT_LINES)
        chunk = lines[start - 1 : start - 1 + limit]
        width = len(str(start + len(chunk)))
        out = []
        for n, line in enumerate(chunk, start=start):
            if len(line) > READ_MAX_LINE_CHARS:
                line = line[:READ_MAX_LINE_CHARS] + " […]"
            out.append(f"{n:>{width}}\t{line}")
        rest = len(lines) - (start - 1 + len(chunk))
        if rest > 0:
            out.append(f"\n[{rest} more lines; read with offset={start + len(chunk)}]")
        return ToolResult("\n".join(out))


class WriteTool(Tool):
    name = "write"
    description = (
        "Create a file, or replace one you have read, with the given content. Parent "
        "directories are created. Prefer edit for changes to existing files."
    )
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"],
        "additionalProperties": False,
    }
    read_only = False

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.sandbox is None:
            return ToolResult(NO_SANDBOX, True)
        path = _path(args)
        content = args.get("content")
        if not isinstance(content, str):
            return ToolResult("content must be a string", True)
        current = await _current(ctx, path)
        problem = _stale(ctx, path, current)
        if problem:
            return ToolResult(problem, True)
        data = content.encode("utf-8")
        await ctx.sandbox.write(path, data)
        ctx.file_hashes[path] = _hash(data)
        verb = "Created" if current is None else "Overwrote"
        return ToolResult(f"{verb} {path} ({len(content.splitlines())} lines).")


class EditTool(Tool):
    name = "edit"
    description = (
        "Replace exact text in a file you have read. old_string must match exactly "
        "(including whitespace) and be unique, unless replace_all is true. Include enough "
        "surrounding lines to make it unique."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
            "replace_all": {"type": "boolean"},
        },
        "required": ["path", "old_string", "new_string"],
        "additionalProperties": False,
    }
    read_only = False

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.sandbox is None:
            return ToolResult(NO_SANDBOX, True)
        path = _path(args)
        old = args.get("old_string")
        new = args.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str):
            return ToolResult("old_string and new_string must be strings", True)
        if not old:
            return ToolResult("old_string is empty; use write to create a file.", True)
        if old == new:
            return ToolResult("old_string and new_string are the same.", True)
        current = await _current(ctx, path)
        if current is None:
            return ToolResult(f"{path} does not exist.", True)
        problem = _stale(ctx, path, current)
        if problem:
            return ToolResult(problem, True)
        text = _decode(current, path)
        count = text.count(old)
        if count == 0:
            return ToolResult(
                f"old_string was not found in {path}. Read the file again and copy the text "
                "exactly.", True,
            )
        if count > 1 and not args.get("replace_all"):
            return ToolResult(
                f"old_string occurs {count} times in {path}. Add surrounding lines to make it "
                "unique, or set replace_all.", True,
            )
        updated = text.replace(old, new) if args.get("replace_all") else text.replace(old, new, 1)
        data = updated.encode("utf-8")
        await ctx.sandbox.write(path, data)
        ctx.file_hashes[path] = _hash(data)
        n = count if args.get("replace_all") else 1
        return ToolResult(f"Edited {path} ({n} replacement{'s' if n != 1 else ''}).")


class GlobTool(Tool):
    name = "glob"
    description = (
        "List files matching a glob pattern (e.g. 'src/**/*.ts'), respecting .gitignore. "
        "Returns paths relative to the search directory."
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string", "description": "Directory to search (default /workspace)."},
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.sandbox is None:
            return ToolResult(NO_SANDBOX, True)
        pattern = str(args.get("pattern") or "").strip()
        if not pattern:
            return ToolResult("pattern is required", True)
        where = resolve_path(str(args.get("path") or "."))
        result = await ctx.sandbox.exec(
            ["rg", "--files", "--hidden", "--glob", "!.git", "--glob", pattern, "--sort", "path"],
            cwd=where, timeout=60,
        )
        if result.exit_code == 1 and not result.stdout:
            return ToolResult("No files match.")
        if result.exit_code not in (0, 1):
            return ToolResult(f"glob failed: {result.output.strip()}", True)
        files = result.stdout.splitlines()
        shown = files[:LIST_LIMIT]
        more = f"\n[{len(files) - LIST_LIMIT} more]" if len(files) > LIST_LIMIT else ""
        return ToolResult("\n".join(shown) + more)


class GrepTool(Tool):
    name = "grep"
    description = (
        "Search file contents with a regular expression (ripgrep syntax), respecting "
        ".gitignore. Returns path:line:text, or only paths with files_only."
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string", "description": "File or directory (default /workspace)."},
            "glob": {"type": "string", "description": "Only files matching this glob."},
            "ignore_case": {"type": "boolean"},
            "files_only": {"type": "boolean"},
            "context": {"type": "integer", "minimum": 0, "maximum": 10},
        },
        "required": ["pattern"],
        "additionalProperties": False,
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.sandbox is None:
            return ToolResult(NO_SANDBOX, True)
        pattern = str(args.get("pattern") or "")
        if not pattern:
            return ToolResult("pattern is required", True)
        argv = ["rg", "--color", "never", "--hidden", "--glob", "!.git"]
        if args.get("files_only"):
            argv.append("--files-with-matches")
        else:
            argv += ["--line-number", "--no-heading", "--max-columns", "400"]
            if args.get("context"):
                argv += ["--context", str(int(args["context"]))]
        if args.get("ignore_case"):
            argv.append("--ignore-case")
        if args.get("glob"):
            argv += ["--glob", str(args["glob"])]
        argv += ["--regexp", pattern, resolve_path(str(args.get("path") or "."))]
        result = await ctx.sandbox.exec(argv, timeout=60)
        if result.exit_code == 1:
            return ToolResult("No matches.")
        if result.exit_code != 0:
            return ToolResult(f"grep failed: {result.output.strip()}", True)
        lines = result.stdout.splitlines()
        more = f"\n[{len(lines) - GREP_LIMIT} more lines]" if len(lines) > GREP_LIMIT else ""
        return ToolResult("\n".join(lines[:GREP_LIMIT]) + more)


class CreatePullRequestTool(Tool):
    name = "create_pull_request"
    description = (
        "Commit any remaining changes, push the session branch and open a pull request "
        "against the project's default branch (or return the one already open). Run the "
        "tests first. Needs the user's approval."
    )
    parameters = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "body": {"type": "string", "description": "Markdown: what changed and why."},
            "draft": {"type": "boolean"},
        },
        "required": ["title"],
        "additionalProperties": False,
    }
    read_only = False
    risk_level = "external"

    def subject(self, args: dict[str, Any]) -> str:
        return str(args.get("title") or "")

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if ctx.git is None:
            return ToolResult("This session isn't linked to a repository.", True)
        title = str(args.get("title") or "").strip()
        if not title:
            return ToolResult("title is required", True)
        pr = await ctx.git.create_pull_request(
            title, str(args.get("body") or ""), bool(args.get("draft"))
        )
        verb = "Opened" if pr.get("created") else "Already open:"
        return ToolResult(f"{verb} pull request #{pr.get('number')}: {pr.get('url')}")


class AskUserTool(Tool):
    """Ask the user a question. The loop runs it: it shows the question and waits
    for the user's next message, which is the answer."""

    name = "ask_user"
    description = (
        "Ask the user a question when a decision is genuinely theirs (not to confirm "
        "routine steps). Their next message is the answer. Offer short options when the "
        "choices are clear."
    )
    parameters = {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
        },
        "required": ["question"],
        "additionalProperties": False,
    }
    # Runs alone in its batch; it changes nothing.
    read_only = False
    risk_level = "read"

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult("ask_user is handled by the agent loop.", True)
