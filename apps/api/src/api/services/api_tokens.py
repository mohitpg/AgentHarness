"""
Personal API tokens: how an external A2A client signs in to /a2a.

A token is ``ahp_`` plus 32 random bytes (url-safe). Only its SHA-256 is
stored, with the first characters for telling tokens apart; the token itself
is shown once, when it's created. Each token acts as its user in one project.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime

PREFIX = "ahp_"
SHOWN_CHARS = 12


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_api_token(token: str) -> bool:
    return token.startswith(PREFIX)


def expired(expires_at: datetime | None, now: datetime | None = None) -> bool:
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:  # SQLite hands back naive UTC
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at <= (now or datetime.now(UTC))
