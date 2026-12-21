"""
The sandbox interface.

A `Sandbox` is one isolated machine per session with the repo cloned at
`/workspace`. Everything the agent does to code goes through four calls:
`exec`, `read`, `write` and background processes (built on `exec` here), so a
new backend only has to implement `_exec`, `read` and `write`.

A `SandboxProvider` creates, resumes, pauses and destroys sandboxes. The runner
keeps the sandbox id on the session row; if the sandbox is gone it creates a
new one, and the runner re-clones the session branch into it.
"""

from __future__ import annotations

import posixpath
import shlex
import uuid
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

WORKDIR = "/workspace"
BACKGROUND_DIR = "/tmp/agentharness-bg"
DEFAULT_TIMEOUT = 120.0
MAX_READ_BYTES = 10_000_000


class SandboxError(Exception):
    """The sandbox backend failed (not the command inside it)."""


class SandboxUnavailable(SandboxError):
    """No sandbox backend is configured, or it can't be reached."""


@dataclass
class ExecResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @property
    def output(self) -> str:
        """stdout then stderr, the way a terminal would show them."""
        if self.stdout and self.stderr:
            sep = "" if self.stdout.endswith("\n") else "\n"
            return f"{self.stdout}{sep}{self.stderr}"
        return self.stdout or self.stderr


@dataclass(frozen=True)
class BackgroundJob:
    id: str
    log_path: str


@dataclass
class SandboxSpec:
    session_id: str
    # none | allowlist | full (enforced by the backend: see docker.py and k8s.py)
    network_mode: str = "allowlist"
    env: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)


def resolve_path(path: str, workdir: str = WORKDIR) -> str:
    """An absolute, normalized POSIX path; relative paths start at ``workdir``."""
    if not path:
        raise ValueError("path is required")
    joined = path if path.startswith("/") else posixpath.join(workdir, path)
    return posixpath.normpath(joined)


def shell_argv(command: str | Sequence[str]) -> list[str]:
    """A shell string runs under bash; a list runs as-is."""
    if isinstance(command, str):
        return ["bash", "-lc", command]
    return list(command)


def with_timeout(argv: list[str], timeout: float | None) -> list[str]:
    """Wrap in coreutils `timeout`: exit 124 means it ran out of time."""
    if not timeout:
        return argv
    return ["timeout", "--kill-after=5", f"{max(1, int(timeout))}s", *argv]


class Sandbox(ABC):
    """One session's isolated machine."""

    id: str
    workdir: str = WORKDIR

    @abstractmethod
    async def _exec(
        self, argv: list[str], *, cwd: str, env: dict[str, str] | None
    ) -> ExecResult: ...

    @abstractmethod
    async def read(self, path: str, *, max_bytes: int = MAX_READ_BYTES) -> bytes:
        """The file's bytes. Raises FileNotFoundError, IsADirectoryError, ValueError (too big)."""

    @abstractmethod
    async def write(self, path: str, data: bytes) -> None:
        """Create or replace a file, creating parent directories."""

    async def exec(
        self,
        command: str | Sequence[str],
        *,
        cwd: str | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        argv = with_timeout(shell_argv(command), timeout)
        result = await self._exec(argv, cwd=resolve_path(cwd or self.workdir), env=env)
        if timeout and result.exit_code in (124, 137):
            result.timed_out = True
        return result

    async def exists(self, path: str) -> bool:
        result = await self.exec(["test", "-e", resolve_path(path, self.workdir)], timeout=30)
        return result.exit_code == 0

    # ── background processes (dev servers, watchers, long builds) ────────────
    async def start_background(
        self, command: str, *, cwd: str | None = None, env: dict[str, str] | None = None
    ) -> BackgroundJob:
        job_id = uuid.uuid4().hex[:8]
        log = f"{BACKGROUND_DIR}/{job_id}.log"
        pid = f"{BACKGROUND_DIR}/{job_id}.pid"
        script = (
            f"mkdir -p {BACKGROUND_DIR} && "
            f"nohup bash -lc {shlex.quote(command)} > {log} 2>&1 < /dev/null & "
            f"echo $! > {pid}"
        )
        result = await self.exec(script, cwd=cwd, env=env, timeout=30)
        if not result.ok:
            raise SandboxError(f"could not start background job: {result.output.strip()}")
        return BackgroundJob(id=job_id, log_path=log)

    async def background_output(self, job_id: str, *, tail_lines: int = 200) -> tuple[str, bool]:
        """The last lines of a job's log, and whether it is still running."""
        safe = "".join(c for c in job_id if c.isalnum())
        log = f"{BACKGROUND_DIR}/{safe}.log"
        pid = f"{BACKGROUND_DIR}/{safe}.pid"
        script = (
            f"tail -n {int(tail_lines)} {log} 2>/dev/null; "
            f"if kill -0 $(cat {pid} 2>/dev/null) 2>/dev/null; then echo; echo __RUNNING__; fi"
        )
        result = await self.exec(script, timeout=30)
        text = result.stdout
        running = text.rstrip().endswith("__RUNNING__")
        if running:
            text = text.rstrip()[: -len("__RUNNING__")].rstrip("\n")
        return text, running

    async def kill_background(self, job_id: str) -> None:
        safe = "".join(c for c in job_id if c.isalnum())
        await self.exec(f"kill $(cat {BACKGROUND_DIR}/{safe}.pid) 2>/dev/null || true", timeout=30)


class SandboxProvider(Protocol):
    name: str

    async def create(self, spec: SandboxSpec) -> Sandbox: ...

    async def resume(self, sandbox_id: str) -> Sandbox | None:
        """The running sandbox (starting it if paused), or None if it is gone."""
        ...

    async def pause(self, sandbox_id: str) -> None: ...

    async def destroy(self, sandbox_id: str) -> None: ...
