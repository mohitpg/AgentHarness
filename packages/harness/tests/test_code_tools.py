"""The sandbox code tools against an in-memory sandbox."""

from __future__ import annotations

import uuid

import pytest
from harness.tools.base import ToolContext
from harness.tools.code import BashTool, EditTool, GrepTool, ReadTool, WriteTool
from sandbox import ExecResult, MemorySandbox


def _ctx(box: MemorySandbox | None) -> ToolContext:
    return ToolContext(session_id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4(),
                       sandbox=box)


@pytest.fixture
def box() -> MemorySandbox:
    return MemorySandbox(files={"/workspace/app.py": b"def f():\n    return 1\n"})


async def test_read_numbers_lines_and_pages(box: MemorySandbox) -> None:
    ctx = _ctx(box)
    out = await ReadTool().run({"path": "app.py"}, ctx)
    assert out.output.splitlines() == ["1\tdef f():", "2\t    return 1"]
    paged = await ReadTool().run({"path": "app.py", "offset": 2, "limit": 1}, ctx)
    assert paged.output == "2\t    return 1"
    missing = await ReadTool().run({"path": "nope.py"}, ctx)
    assert missing.is_error


async def test_edit_needs_a_fresh_read(box: MemorySandbox) -> None:
    ctx = _ctx(box)
    edit = EditTool()
    args = {"path": "app.py", "old_string": "return 1", "new_string": "return 2"}
    assert "haven't read" in (await edit.run(args, ctx)).output

    await ReadTool().run({"path": "app.py"}, ctx)
    box.files["/workspace/app.py"] = b"def f():\n    return 1  # changed by a hook\n"
    assert "changed since" in (await edit.run(args, ctx)).output

    await ReadTool().run({"path": "/workspace/app.py"}, ctx)
    result = await edit.run(args, ctx)
    assert not result.is_error
    assert b"return 2" in box.files["/workspace/app.py"]
    # The tool's own write keeps the file "read": a second edit needs no re-read.
    again = await edit.run({"path": "app.py", "old_string": "return 2", "new_string": "return 3"},
                           ctx)
    assert not again.is_error


async def test_edit_requires_a_unique_match(box: MemorySandbox) -> None:
    box.files["/workspace/dup.txt"] = b"x\nx\n"
    ctx = _ctx(box)
    await ReadTool().run({"path": "dup.txt"}, ctx)
    edit = EditTool()
    many = await edit.run({"path": "dup.txt", "old_string": "x", "new_string": "y"}, ctx)
    assert many.is_error and "2 times" in many.output
    every = await edit.run({"path": "dup.txt", "old_string": "x", "new_string": "y",
                            "replace_all": True}, ctx)
    assert not every.is_error and box.files["/workspace/dup.txt"] == b"y\ny\n"


async def test_write_creates_but_wont_clobber_unread_files(box: MemorySandbox) -> None:
    ctx = _ctx(box)
    write = WriteTool()
    created = await write.run({"path": "src/new.py", "content": "x = 1\n"}, ctx)
    assert created.output.startswith("Created")
    assert box.files["/workspace/src/new.py"] == b"x = 1\n"
    clobber = await write.run({"path": "app.py", "content": ""}, ctx)
    assert clobber.is_error


async def test_bash_reports_exit_codes_and_timeouts() -> None:
    def on_exec(argv: list[str], cwd: str) -> ExecResult:
        if argv[-1] == "sleep 999":
            return ExecResult(124, stdout="partial")
        return ExecResult(1, stdout="out\n", stderr="err\n")

    ctx = _ctx(MemorySandbox(on_exec=on_exec))
    failed = await BashTool().run({"command": "make test"}, ctx)
    assert failed.is_error and failed.output == "out\nerr\n\n[exit code 1]"
    slow = await BashTool().run({"command": "sleep 999", "timeout": 5}, ctx)
    assert slow.is_error and "timed out after 5s" in slow.output


async def test_grep_no_matches_is_not_an_error() -> None:
    ctx = _ctx(MemorySandbox(on_exec=lambda argv, cwd: ExecResult(1)))
    result = await GrepTool().run({"pattern": "TODO"}, ctx)
    assert not result.is_error and result.output == "No matches."


async def test_tools_explain_a_missing_sandbox() -> None:
    result = await BashTool().run({"command": "ls"}, _ctx(None))
    assert result.is_error and "no sandbox" in result.output
