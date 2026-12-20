"""
Encrypted credentials: the HTTP headers of MCP servers and A2A agents.

Stored as Fernet tokens of a JSON object, under CREDENTIALS_KEY. The API
encrypts what the user enters and never returns it; the runner decrypts it
when it connects. A key that isn't itself a Fernet key (any long random
string) is stretched into one with SHA-256, so `openssl rand -hex 32` works.

Without a key nothing can be stored: `encrypt_json` raises
`CredentialsUnavailable`, and the API answers 503 with the reason.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class CredentialsUnavailable(RuntimeError):
    """CREDENTIALS_KEY is unset, or the stored value can't be decrypted with it."""


def _fernet(key: str) -> Fernet:
    key = key.strip()
    if not key:
        raise CredentialsUnavailable(
            "CREDENTIALS_KEY is not set, so credentials can't be stored or read."
        )
    try:
        if len(base64.urlsafe_b64decode(key.encode())) == 32:
            return Fernet(key.encode())
    except (binascii.Error, ValueError):
        pass
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def encrypt_json(key: str, value: dict[str, Any]) -> str:
    return _fernet(key).encrypt(json.dumps(value).encode()).decode()


def decrypt_json(key: str, token: str | None) -> dict[str, Any]:
    if not token:
        return {}
    try:
        data = json.loads(_fernet(key).decrypt(token.encode()))
    except InvalidToken as exc:
        raise CredentialsUnavailable(
            "Stored credentials can't be decrypted (was CREDENTIALS_KEY changed?)."
        ) from exc
    return data if isinstance(data, dict) else {}


def encrypt_headers(key: str, headers: dict[str, str]) -> str | None:
    """None for no headers: nothing to encrypt, and no key needed."""
    clean = {k.strip(): v for k, v in headers.items() if k.strip()}
    return encrypt_json(key, clean) if clean else None


def decrypt_headers(key: str, token: str | None) -> dict[str, str]:
    return {str(k): str(v) for k, v in decrypt_json(key, token).items()}
