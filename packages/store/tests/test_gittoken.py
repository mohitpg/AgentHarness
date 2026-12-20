"""Session-scoped git proxy tokens."""

from __future__ import annotations

import uuid

import pytest
from store.gittoken import InvalidGitToken, mint_git_token, verify_git_token


def test_round_trip() -> None:
    sid = uuid.uuid4()
    token = mint_git_token("secret", sid)
    assert verify_git_token("secret", token).session_id == sid
    # Usable as the password in a URL without escaping.
    assert all(c.isalnum() or c in "-_." for c in token)


@pytest.mark.parametrize(
    "mangle",
    [
        lambda t: t[:-2] + "xx",  # signature
        lambda t: t.replace("ahg1", "ahg2"),  # version
        lambda t: "garbage",
    ],
)
def test_tampering_is_rejected(mangle) -> None:  # type: ignore[no-untyped-def]
    token = mint_git_token("secret", uuid.uuid4())
    with pytest.raises(InvalidGitToken):
        verify_git_token("secret", mangle(token))


def test_wrong_secret_and_expiry() -> None:
    token = mint_git_token("secret", uuid.uuid4())
    with pytest.raises(InvalidGitToken):
        verify_git_token("other", token)
    expired = mint_git_token("secret", uuid.uuid4(), ttl_seconds=-1)
    with pytest.raises(InvalidGitToken, match="expired"):
        verify_git_token("secret", expired)
