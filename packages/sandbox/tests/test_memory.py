"""The sandbox base helpers, through the in-memory backend."""

from __future__ import annotations

import pytest
from sandbox import ExecResult, MemoryProvider, MemorySandbox, SandboxSpec, resolve_path
from sandbox.base import shell_argv, with_timeout


def test_paths_resolve_under_the_workspace() -> None:
    assert resolve_path("src/a.py") == "/workspace/src/a.py"
    assert resolve_path("../etc/passwd") == "/etc/passwd"
    assert resolve_path("/tmp/x/../y") == "/tmp/y"
    with pytest.raises(ValueError):
        resolve_path("")


def test_commands_get_a_shell_and_a_timeout() -> None:
    assert shell_argv("ls -la") == ["bash", "-lc", "ls -la"]
    assert shell_argv(["git", "status"]) == ["git", "status"]
    assert with_timeout(["true"], 30) == ["timeout", "--kill-after=5", "30s", "true"]
    assert with_timeout(["true"], None) == ["true"]


async def test_exec_marks_timeouts() -> None:
    box = MemorySandbox(on_exec=lambda argv, cwd: ExecResult(124))
    assert (await box.exec("sleep 9", timeout=1)).timed_out
    assert box.commands == [["bash", "-lc", "sleep 9"]]


async def test_files_and_directories() -> None:
    box = MemorySandbox()
    await box.write("a/b.txt", b"hi")
    assert await box.read("/workspace/a/b.txt") == b"hi"
    assert await box.exists("a")
    with pytest.raises(IsADirectoryError):
        await box.read("a")
    with pytest.raises(FileNotFoundError):
        await box.read("missing")
    with pytest.raises(ValueError):
        await box.read("a/b.txt", max_bytes=1)


async def test_provider_lifecycle() -> None:
    provider = MemoryProvider()
    box = await provider.create(SandboxSpec(session_id="s1"))
    await provider.pause(box.id)
    assert (await provider.resume(box.id)) is box and not box.paused
    await provider.destroy(box.id)
    assert await provider.resume(box.id) is None
