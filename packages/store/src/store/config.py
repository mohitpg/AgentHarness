"""
Connection settings shared by the API, the runner and Alembic.

Read from the environment / repo-root .env, so one file drives every process.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# config.py → store → src → store → packages → <repo root>
_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


class StoreSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    database_url: str = (
        "postgresql+asyncpg://agentharness:agentharness@localhost:5433/agentharness"
    )
    redis_url: str = "redis://localhost:6379/0"
    debug: bool = False


@lru_cache
def get_store_settings() -> StoreSettings:
    return StoreSettings()
