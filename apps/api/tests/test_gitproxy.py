"""The git proxy's push filter: only the session's branch, never deleted."""

from __future__ import annotations

import pytest
from api.routers.gitproxy import ZERO_OID, PushRejected, check_push, parse_push_commands

OLD = "a" * 40
NEW = "b" * 40
BRANCH = "agentharness/1234"


def pkt(line: str) -> bytes:
    data = line.encode()
    return f"{len(data) + 4:04x}".encode() + data


def body(*lines: str) -> bytes:
    return b"".join(pkt(line) for line in lines) + b"0000PACK...binary..."


def test_parses_commands_with_capabilities() -> None:
    raw = body(f"{OLD} {NEW} refs/heads/{BRANCH}\0report-status side-band-64k\n")
    assert parse_push_commands(raw) == [(OLD, NEW, f"refs/heads/{BRANCH}")]


def test_the_session_branch_is_allowed() -> None:
    check_push(parse_push_commands(body(f"{OLD} {NEW} refs/heads/{BRANCH}\n")), BRANCH)


@pytest.mark.parametrize(
    "lines",
    [
        [f"{OLD} {NEW} refs/heads/main\n"],
        [f"{OLD} {NEW} refs/heads/{BRANCH}\n", f"{OLD} {NEW} refs/tags/v1\n"],
        [f"{OLD} {ZERO_OID} refs/heads/{BRANCH}\n"],
    ],
)
def test_other_refs_and_deletes_are_rejected(lines: list[str]) -> None:
    with pytest.raises(PushRejected):
        check_push(parse_push_commands(body(*lines)), BRANCH)


def test_malformed_requests_are_rejected() -> None:
    with pytest.raises(PushRejected):
        parse_push_commands(b"zzzz")
    with pytest.raises(PushRejected):
        parse_push_commands(pkt(f"{OLD} {NEW} refs/heads/{BRANCH}\n"))  # no flush
