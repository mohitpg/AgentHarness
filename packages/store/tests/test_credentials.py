"""Encrypted MCP / A2A credentials."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from store.credentials import (
    CredentialsUnavailable,
    decrypt_headers,
    encrypt_headers,
)


@pytest.mark.parametrize("key", ["a" * 64, Fernet.generate_key().decode()])
def test_round_trip(key: str) -> None:
    token = encrypt_headers(key, {"Authorization": "Bearer s3cret", " ": "dropped"})
    assert token is not None and "s3cret" not in token
    assert decrypt_headers(key, token) == {"Authorization": "Bearer s3cret"}


def test_no_headers_needs_no_key() -> None:
    assert encrypt_headers("", {}) is None
    assert decrypt_headers("", None) == {}


def test_missing_key_refuses_to_store() -> None:
    with pytest.raises(CredentialsUnavailable):
        encrypt_headers("", {"X-Api-Key": "k"})


def test_wrong_key_is_reported() -> None:
    token = encrypt_headers("one-key", {"X-Api-Key": "k"})
    with pytest.raises(CredentialsUnavailable, match="CREDENTIALS_KEY"):
        decrypt_headers("another-key", token)
