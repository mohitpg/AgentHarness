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
    # How long a run waits for an approval or an ask_user answer before it
    # parks as awaiting_input and frees its slot.
    input_timeout_seconds: float = 600

    # ── Tools ────────────────────────────────────────────────────────────────
    serper_api_key: str = ""

    # ── Project extensions: MCP servers and external A2A agents ─────────────
    # Decrypts their stored headers (same value as the API's).
    credentials_key: str = ""
    mcp_connect_timeout_seconds: float = 15
    # Longest a call_agent call waits for the external agent to finish.
    a2a_timeout_seconds: float = 300
    # Let MCP servers and agents live on private addresses (localhost, the
    # LAN). Local development only: on a hosted runner it opens the cluster.
    extensions_allow_private_urls: bool = False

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

    # ── Sandbox (repo sessions) ───────────────────────────────────────────────
    # none: repo sessions are refused with a clear message; docker: one hardened
    # container per session on this machine's Docker; k8s: one gVisor pod per
    # session through GKE Agent Sandbox (set by the Helm chart); memory: tests only.
    sandbox_provider: str = "none"
    sandbox_image: str = "agentharness-sandbox:latest"
    sandbox_cpus: float = 2.0
    sandbox_memory: str = "4g"
    sandbox_pids: int = 512
    sandbox_network: str = "bridge"
    # network_mode=allowlist: the sandbox joins this internal Docker network,
    # whose only way out is the egress proxy (infra/docker-compose.yml, `egress`).
    # Empty values turn the proxy off (allowlist then behaves like full).
    sandbox_allowlist_network: str = "agentharness-sandbox"
    sandbox_proxy_url: str = "http://egress:3128"
    # SANDBOX_PROVIDER=k8s. SANDBOX_MEMORY is then a Kubernetes quantity (4Gi), and
    # SANDBOX_PROXY_URL / SANDBOX_GIT_BASE_URL are the in-cluster addresses.
    sandbox_namespace: str = "agentharness-sandboxes"
    sandbox_runtime_class: str = "gvisor"
    sandbox_workspace_size: str = "10Gi"
    sandbox_ephemeral_storage: str = "5Gi"
    sandbox_ready_timeout_seconds: float = 420
    # Idle sandboxes are stopped after this many minutes and deleted (with
    # their volume) after this many days; the branch keeps the work.
    sandbox_idle_stop_minutes: float = 30
    sandbox_delete_days: float = 7
    sandbox_cleanup_interval_seconds: float = 300
    # The API as the sandbox sees it, for the git proxy remote.
    sandbox_git_base_url: str = "http://host.docker.internal:8000"

    # ── Git proxy tokens + GitHub App (same values as the API) ───────────────
    secret_key: str = "CHANGE_ME_IN_PRODUCTION"
    github_app_id: str = ""
    github_app_slug: str = ""
    github_app_private_key: str = ""
    github_app_private_key_path: str = ""

    @property
    def attachment_path(self) -> Path:
        return Path(self.attachment_dir or Path(tempfile.gettempdir()) / "agentharness_attachments")


@lru_cache
def get_runner_settings() -> RunnerSettings:
    return RunnerSettings()
