"""
Application settings loaded from environment variables / .env file.
All services that need config import `get_settings()` from here.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo-root .env, resolved absolutely so it loads no matter which directory
# a process starts from (alembic runs from apps/api, workers from services/...).
# config.py → src/api/ → apps/api/ → apps/ → <repo root>
_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── App ──────────────────────────────────────────────────────────────────
    app_name: str = "AgentHarness API"
    app_version: str = "0.1.0"
    app_env: str = "development"
    debug: bool = False

    # ── CORS ─────────────────────────────────────────────────────────────────
    # Comma-separated browser origins allowed to call the API. The packaged
    # desktop app serves its renderer from app://agentharness. DEBUG=true allows any
    # origin (e.g. the Vite dev server).
    cors_origins: str = "app://agentharness"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    # ── Database ─────────────────────────────────────────────────────────────
    database_url: str = (
        "postgresql+asyncpg://agentharness:agentharness@localhost:5433/agentharness"
    )

    # ── Redis (live event fan-out + cancel signals) ──────────────────────────
    redis_url: str = "redis://localhost:6379/0"

    # ── Auth (JWT) ────────────────────────────────────────────────────────────
    secret_key: str = "CHANGE_ME_IN_PRODUCTION"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # ── Google OAuth ──────────────────────────────────────────────────────────
    # A "Desktop app" OAuth client from Google Cloud Console. The desktop runs
    # the browser + loopback-redirect half of the flow (PKCE); the gateway owns
    # the secret and does the code exchange, so it never reaches Electron.
    google_client_id: str = ""
    google_client_secret: str = ""
    # Comma-separated emails that are made admins on sign-in. Empty → the first
    # user to sign in becomes the admin.
    auth_admin_emails: str = ""

    # Comma-separated emails allowed to sign in. Signed-in users run code and
    # models on the server's keys, so set it on any reachable deployment.
    # Empty → anyone with a Google account can sign in.
    auth_allowed_emails: str = ""

    @property
    def admin_emails(self) -> set[str]:
        return {e.strip().lower() for e in self.auth_admin_emails.split(",") if e.strip()}

    @property
    def allowed_emails(self) -> set[str]:
        return {e.strip().lower() for e in self.auth_allowed_emails.split(",") if e.strip()}

    # ── Spend limit ──────────────────────────────────────────────────────────
    # Most a user may spend on models over the last 30 days, in USD (the cost
    # of their sessions active in that window). 0 → no limit.
    user_spend_limit_usd: float = 0.0

    # ── RAG ──────────────────────────────────────────────────────────────────
    # Embedding model + dimension. `rag_embedding_dim` MUST match the vector(N)
    rag_embedding_model: str = "BAAI/bge-small-en-v1.5"
    rag_embedding_dim: int = 384
    rag_reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    rag_chunk_tokens: int = 512
    rag_chunk_overlap: int = 64
    rag_candidate_k: int = 20  # candidates pulled from each retriever pre-rerank
    rag_top_k: int = 5  # chunks returned after reranking
    rag_max_upload_bytes: int = 10_000_000  # 10 MB upload cap
    # Where the API stages uploaded documents for the runner to index.
    # Empty → <system temp>/agentharness_uploads (API + runner share the host).
    rag_upload_dir: str = ""

    # ── Attachments (files on user messages) ──────────────────────────────────
    # Staged here by POST /attachments and read back by the runner (view_image)
    # and GET /attachments/{id}. Empty → <system temp>/agentharness_attachments.
    attachment_dir: str = ""
    attachment_max_bytes: int = 10_000_000  # 10 MB upload cap

    # ── Sessions ─────────────────────────────────────────────────────────────
    # Seconds between SSE keep-alive comments on /sessions/{id}/events.
    sse_keepalive_seconds: float = 15.0

    # ── Models (OpenRouter) ──────────────────────────────────────────────────
    # The model picker lists OpenRouter's tool-capable models; MODEL_MAIN is
    # the default the runner uses when a session doesn't pick one.
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    model_main: str = Field(
        default="recursive/flint-v1.1:free",
        validation_alias=AliasChoices("MODEL_MAIN", "OPENROUTER_MODEL"),
    )

    # ── GitHub App ───────────────────────────────────────────────────────────
    # Register an App with contents + pull requests read/write, "Request user
    # authorization (OAuth) during installation" on, and the callback URL
    # <API>/github/callback. The private key is the PEM itself (\n allowed)
    # or a path to it.
    github_app_id: str = ""
    github_app_slug: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    github_app_private_key: str = ""
    github_app_private_key_path: str = ""
    # Largest push the git proxy accepts, in bytes.
    git_proxy_max_push_bytes: int = 500_000_000

    # ── Extensions: MCP servers, external agents, the /a2a endpoint ─────────
    # Encrypts the headers saved with MCP servers and A2A agents (the runner
    # needs the same value). Any long random string, e.g. `openssl rand -hex 32`.
    credentials_key: str = ""
    # The API's public URL, advertised in the A2A agent card. Empty: the URL
    # the card was requested on.
    public_base_url: str = ""
    # How long a blocking A2A message/send waits for the run to finish before
    # answering with the task still "working" (the client then polls).
    a2a_wait_seconds: float = 60.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
