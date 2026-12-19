"""Runner settings, from the environment / repo-root .env."""

from __future__ import annotations

import tempfile
from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# config.py → runner → src → runner → apps → <repo root>
_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


class RunnerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    database_url: str = (
        "postgresql+asyncpg://agentharness:agentharness@localhost:5433/agentharness"
    )
    redis_url: str = "redis://localhost:6379/0"

    # Runs executed at once by this process.
    runner_concurrency: int = 4
    # How often an idle runner polls the queue.
    runner_poll_seconds: float = 1.0

    # ── Models (OpenRouter ids), one per role ────────────────────────────────
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    # OPENROUTER_MODEL is the AgentIDE-era name for the same setting.
    model_main: str = Field(
        default="recursive/flint-v1.1:free",
        validation_alias=AliasChoices("MODEL_MAIN", "OPENROUTER_MODEL"),
    )
    model_subagent: str = "recursive/flint-v1.1:free"
    model_compact: str = "recursive/flint-v1.1:free"
    model_vision: str = "recursive/flint-v1.1:free"
    llm_max_tokens: int = 8192

    # ── Per-run limits ───────────────────────────────────────────────────────
    run_max_turns: int = 40
    run_max_cost_usd: float = 2.0
    run_max_seconds: float = 1800

    # ── Tools ────────────────────────────────────────────────────────────────
    serper_api_key: str = ""

    # ── RAG (must match the API's values) ────────────────────────────────────
    rag_embedding_model: str = "BAAI/bge-small-en-v1.5"
    rag_embedding_dim: int = 384
    rag_reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    rag_chunk_tokens: int = 512
    rag_chunk_overlap: int = 64
    rag_candidate_k: int = 20
    rag_top_k: int = 5

    # Staging dir the API writes attachments to (shared host or volume).
    attachment_dir: str = ""

    @property
    def attachment_path(self) -> Path:
        return Path(self.attachment_dir or Path(tempfile.gettempdir()) / "agentharness_attachments")


@lru_cache
def get_runner_settings() -> RunnerSettings:
    return RunnerSettings()
