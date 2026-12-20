"""
Session-scoped tokens for the API's git proxy.

The sandbox's `origin` is `<api>/git/<session>.git`, authenticated with one of
these as the HTTP Basic password. A token names one session and expires; the
proxy swaps it for the real GitHub installation token, which never enters the
sandbox. The runner mints them and the API verifies them, both with SECRET_KEY.

Format: base64url(json payload) "." base64url(HMAC-SHA256(payload)).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass

_PREFIX = "ahg1"  # versioned, so a future format can coexist


class InvalidGitToken(Exception):
    pass


@dataclass(frozen=True)
class GitToken:
    session_id: uuid.UUID
    expires_at: int


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, body: str) -> str:
    key = hashlib.sha256(f"git-proxy:{secret}".encode()).digest()
    return _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())


def mint_git_token(secret: str, session_id: uuid.UUID, ttl_seconds: int = 24 * 3600) -> str:
    body = _b64(
        json.dumps({"s": str(session_id), "e": int(time.time()) + ttl_seconds}).encode()
    )
    return f"{_PREFIX}.{body}.{_sign(secret, body)}"


def verify_git_token(secret: str, token: str) -> GitToken:
    try:
        prefix, body, sig = token.split(".")
    except ValueError as exc:
        raise InvalidGitToken("malformed") from exc
    if prefix != _PREFIX or not hmac.compare_digest(sig, _sign(secret, body)):
        raise InvalidGitToken("bad signature")
    try:
        claims = json.loads(_unb64(body))
        session_id = uuid.UUID(str(claims["s"]))
        expires = int(claims["e"])
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidGitToken("malformed") from exc
    if expires < time.time():
        raise InvalidGitToken("expired")
    return GitToken(session_id=session_id, expires_at=expires)
