"""
ORM models.

  users, refresh_tokens   sign-in
  projects                the isolation boundary inside an account
  sessions                one agent conversation (replaces `conversations`)
  events                  the append-only session log (replaces messages, tasks
                          and LangGraph checkpoints); primary key (session_id, seq)
  runs                    the job queue: agent turns, document indexing, GC
  attachments             files attached to user messages (replaces `images`)
  github_installations    GitHub App installations a user has connected
  mcp_servers             remote MCP servers per project (encrypted headers)
  a2a_agents              external A2A agents per project (encrypted headers)
  definitions             custom subagents and skills per project
  api_tokens              personal tokens for the platform's own /a2a endpoint

`rag_documents` / `rag_chunks` are owned by `packages/rag` through raw SQL and
created by the migration, not declared here.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from store.db import Base, JSONType, TimestampMixin


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _owner(table: str, *, nullable: bool = False) -> Mapped[Any]:
    return mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{table}.id", ondelete="CASCADE"),
        nullable=nullable,
        index=True,
    )


class User(Base, TimestampMixin):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    google_sub: Mapped[str | None] = mapped_column(
        String(255), unique=True, nullable=True, index=True
    )
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email!r}>"


class RefreshToken(Base, TimestampMixin):
    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Project(Base, TimestampMixin):
    __tablename__ = "projects"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = _owner("users")
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # GitHub repo ("owner/name"), its default branch, and the App installation
    # that grants access to it (github_installations.installation_id).
    repo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    default_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    installation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Extra system-prompt text for every session in the project.
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    setup_script: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Sandbox egress: none | allowlist | full.
    network_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="allowlist")
    # Fernet-encrypted JSON of env vars for the sandbox (CREDENTIALS_KEY).
    env_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Allow/ask/deny rules over the permission mode: [{tool, action, pattern?}].
    permission_rules: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONType, nullable=False, default=list
    )


class AgentSession(Base, TimestampMixin):
    """One conversation with the agent. Its history is the `events` log."""

    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    project_id: Mapped[uuid.UUID] = _owner("projects")
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # idle | running | awaiting_input | error
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="idle")
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # plan | auto | ask
    permission_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="auto")
    base_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    work_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sandbox_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Highest `events.seq` handed out; bumped under the row lock on every append.
    last_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    input_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False, default=0)


class Event(Base):
    """One entry of a session's append-only log."""

    __tablename__ = "events"

    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    # "main" for the top-level agent
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, default="main")
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


RUN_ACTIVE = ("queued", "running")
# awaiting_input is not active: a parked run holds no slot and doesn't block a
# new run, which the user's answer queues.
RUN_TERMINAL = ("succeeded", "failed", "cancelled", "awaiting_input")


class Run(Base):
    """A unit of queued work, claimed by a runner under a lease."""

    __tablename__ = "runs"
    __table_args__ = (
        # One active agent run per session: a second POST /messages just steers it.
        Index(
            "uq_runs_one_active_agent_run",
            "session_id",
            unique=True,
            postgresql_where=text("kind = 'agent' AND status IN ('queued', 'running')"),
            sqlite_where=text("kind = 'agent' AND status IN ('queued', 'running')"),
        ),
        Index("ix_runs_claim", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    # agent | index_document | sandbox_gc
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # queued | running | awaiting_input | succeeded | failed | cancelled
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True,
        index=True,
    )
    user_id: Mapped[uuid.UUID | None] = _owner("users", nullable=True)
    project_id: Mapped[uuid.UUID | None] = _owner("projects", nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Attachment(Base, TimestampMixin):
    """A file attached to a user message, staged on disk."""

    __tablename__ = "attachments"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    project_id: Mapped[uuid.UUID] = _owner("projects")
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=True,
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class GitHubInstallation(Base, TimestampMixin):
    """A GitHub App installation the user proved they can access."""

    __tablename__ = "github_installations"
    __table_args__ = (
        Index("uq_github_installations_user_installation", "user_id", "installation_id",
              unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    installation_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    account_login: Mapped[str] = mapped_column(String(255), nullable=False)
    # User | Organization
    account_type: Mapped[str] = mapped_column(String(32), nullable=False, default="User")


class McpServer(Base, TimestampMixin):
    """A remote MCP server (streamable HTTP) whose tools a project's sessions get."""

    __tablename__ = "mcp_servers"
    __table_args__ = (
        Index("uq_mcp_servers_project_name", "project_id", "name", unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    project_id: Mapped[uuid.UUID] = _owner("projects")
    # Slug; tools are exposed to the model as "<name>__<tool>".
    name: Mapped[str] = mapped_column(String(32), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    # Fernet-encrypted JSON of HTTP headers (e.g. Authorization), CREDENTIALS_KEY.
    headers_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Names of the headers stored, so the settings page can show them.
    header_names: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    # Which of the server's tools are exposed (empty: all).
    tool_allowlist: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class A2AAgent(Base, TimestampMixin):
    """An external agent reachable over A2A, offered through the call_agent tool."""

    __tablename__ = "a2a_agents"
    __table_args__ = (
        Index("uq_a2a_agents_project_name", "project_id", "name", unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    project_id: Mapped[uuid.UUID] = _owner("projects")
    name: Mapped[str] = mapped_column(String(32), nullable=False)
    # The A2A JSON-RPC endpoint.
    url: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    headers_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    header_names: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Definition(Base, TimestampMixin):
    """A custom subagent or skill defined in a project's settings.

    The same fields as the Markdown files a repo can add under `.agentharness/`;
    a repo file with the same name wins over this one.
    """

    __tablename__ = "definitions"
    __table_args__ = (
        Index("uq_definitions_project_kind_name", "project_id", "kind", "name", unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    project_id: Mapped[uuid.UUID] = _owner("projects")
    # agent | skill
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    # The subagent's system prompt, or the skill's instructions.
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # Agents only: {tools?: [..], model?: str, max_turns?: int}.
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class ApiToken(Base, TimestampMixin):
    """A personal API token: lets an external A2A client act in one project."""

    __tablename__ = "api_tokens"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _owner("users")
    project_id: Mapped[uuid.UUID] = _owner("projects")
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # sha256 of the token; the token itself is shown once, at creation.
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    # The first characters, to tell tokens apart in the list.
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
