"""
An in-memory sandbox for tests: a dict of files and a scriptable `exec`.

    box = MemorySandbox(files={"/workspace/a.py": b"print(1)\\n"})
    box.on_exec = lambda argv, cwd: ExecResult(0, "ok\\n")
"""

from __future__ import annotations

import inspect
import posixpath
import uuid
from collections.abc import Awaitable, Callable

from sandbox.base import (
    MAX_READ_BYTES,
    ExecResult,
    Sandbox,
    SandboxSpec,
    resolve_path,
)

ExecHandler = Callable[[list[str], str], ExecResult | Awaitable[ExecResult]]


def _strip_timeout(argv: list[str]) -> list[str]:
    # with_timeout() prefixes ["timeout", "--kill-after=5", "<n>s"].
    if len(argv) > 3 and argv[0] == "timeout":
        return argv[3:]
    return argv


class MemorySandbox(Sandbox):
    def __init__(
        self,
        files: dict[str, bytes] | None = None,
        *,
        on_exec: ExecHandler | None = None,
        sandbox_id: str | None = None,
    ) -> None:
        self.id = sandbox_id or f"mem-{uuid.uuid4().hex[:8]}"
        self.files: dict[str, bytes] = {resolve_path(k): v for k, v in (files or {}).items()}
        self.on_exec = on_exec
        self.commands: list[list[str]] = []
        self.paused = False

    async def _exec(
        self, argv: list[str], *, cwd: str, env: dict[str, str] | None
    ) -> ExecResult:
        argv = _strip_timeout(argv)
        self.commands.append(argv)
        if argv[:2] == ["test", "-e"]:
            path = argv[2]
            found = path in self.files or any(f.startswith(path + "/") for f in self.files)
            return ExecResult(0 if found else 1)
        if self.on_exec is None:
            return ExecResult(127, stderr=f"{argv[0]}: not available in MemorySandbox\n")
        result = self.on_exec(argv, cwd)
        if inspect.isawaitable(result):
            result = await result
        return result

    async def read(self, path: str, *, max_bytes: int = MAX_READ_BYTES) -> bytes:
        full = resolve_path(path, self.workdir)
        if full not in self.files:
            if any(f.startswith(full + "/") for f in self.files):
                raise IsADirectoryError(full)
            raise FileNotFoundError(full)
        data = self.files[full]
        if len(data) > max_bytes:
            raise ValueError(f"{full} is {len(data)} bytes (limit {max_bytes})")
        return data

    async def write(self, path: str, data: bytes) -> None:
        self.files[resolve_path(path, self.workdir)] = data

    def listing(self, under: str = "/workspace") -> list[str]:
        base = posixpath.normpath(under)
        return sorted(f for f in self.files if f.startswith(base + "/"))


class MemoryProvider:
    """A provider over MemorySandboxes (tests, and SANDBOX_PROVIDER=memory)."""

    name = "memory"

    def __init__(self, on_exec: ExecHandler | None = None) -> None:
        self.sandboxes: dict[str, MemorySandbox] = {}
        self.on_exec = on_exec
        self.specs: dict[str, SandboxSpec] = {}

    async def create(self, spec: SandboxSpec) -> MemorySandbox:
        box = MemorySandbox(on_exec=self.on_exec)
        self.sandboxes[box.id] = box
        self.specs[box.id] = spec
        return box

    async def resume(self, sandbox_id: str) -> MemorySandbox | None:
        box = self.sandboxes.get(sandbox_id)
        if box is not None:
            box.paused = False
        return box

    async def pause(self, sandbox_id: str) -> None:
        if sandbox_id in self.sandboxes:
            self.sandboxes[sandbox_id].paused = True

    async def destroy(self, sandbox_id: str) -> None:
        self.sandboxes.pop(sandbox_id, None)
