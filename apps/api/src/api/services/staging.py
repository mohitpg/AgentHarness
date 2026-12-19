"""Where uploaded bytes wait on disk for the runner (shared host or volume)."""

from __future__ import annotations

import contextlib
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path

from fastapi import HTTPException, status


def staging_dir(configured: str, default_name: str) -> Path:
    base = Path(configured) if configured else Path(tempfile.gettempdir()) / default_name
    base.mkdir(parents=True, exist_ok=True)
    return base


def safe_name(name: str, fallback: str = "file") -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:120] or fallback


def check_size(data: bytes, limit: int) -> None:
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Empty file")
    if len(data) > limit:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"File exceeds {limit} byte limit"
        )


def remove_files(paths: Iterable[str]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):
            Path(path).unlink()
