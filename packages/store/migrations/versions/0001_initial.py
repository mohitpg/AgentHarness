"""initial AgentHarness schema

Revision ID: 0001
Revises:
Create Date: 2026-12-19 00:00:00.000000

Replaces the AgentIDE migrations 0001–0009 (nothing is carried over; start from
a fresh database).

  users, refresh_tokens, projects   sign-in and the isolation boundary
  sessions                          one agent conversation
  events                            the append-only session log, PK (session_id, seq)
  runs                              the job queue (agent, index_document, sandbox_gc)
  attachments                       files attached to user messages
  rag_documents, rag_chunks         RAG storage, owned by packages/rag via raw SQL
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def _id() -> sa.Column:
    return sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    ]


def _fk(name: str, table: str, *, nullable: bool = False, ondelete: str = "CASCADE") -> sa.Column:
    return sa.Column(name, UUID, sa.ForeignKey(f"{table}.id", ondelete=ondelete),
                     nullable=nullable)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "users",
        _id(),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("google_sub", sa.String(255), nullable=True),
        sa.Column("display_name", sa.String(255), nullable=True),
        sa.Column("avatar_url", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_superuser", sa.Boolean(), nullable=False, server_default=sa.false()),
        *_timestamps(),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_google_sub", "users", ["google_sub"], unique=True)

    op.create_table(
        "refresh_tokens",
        _id(),
        _fk("user_id", "users"),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])
    op.create_index("ix_refresh_tokens_token_hash", "refresh_tokens", ["token_hash"], unique=True)

    op.create_table(
        "projects",
        _id(),
        _fk("owner_id", "users"),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("repo", sa.String(255), nullable=True),
        sa.Column("default_branch", sa.String(255), nullable=True),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column("setup_script", sa.Text(), nullable=True),
        sa.Column("network_mode", sa.String(16), nullable=False, server_default="allowlist"),
        sa.Column("env_encrypted", sa.Text(), nullable=True),
        *_timestamps(),
    )
    op.create_index("ix_projects_owner_id", "projects", ["owner_id"])

    op.create_table(
        "sessions",
        _id(),
        _fk("user_id", "users"),
        _fk("project_id", "projects"),
        sa.Column("title", sa.String(255), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="idle"),
        sa.Column("model", sa.String(255), nullable=True),
        sa.Column("permission_mode", sa.String(16), nullable=False, server_default="auto"),
        sa.Column("base_branch", sa.String(255), nullable=True),
        sa.Column("work_branch", sa.String(255), nullable=True),
        sa.Column("sandbox_id", sa.String(255), nullable=True),
        sa.Column("last_seq", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        *_timestamps(),
    )
    op.create_index("ix_sessions_user_id", "sessions", ["user_id"])
    op.create_index("ix_sessions_project_id", "sessions", ["project_id"])

    op.create_table(
        "events",
        sa.Column("session_id", UUID, sa.ForeignKey("sessions.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("run_id", UUID, nullable=True),
        sa.Column("agent_id", sa.String(64), nullable=False, server_default="main"),
        sa.Column("type", sa.String(64), nullable=False),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.PrimaryKeyConstraint("session_id", "seq"),
    )

    op.create_table(
        "runs",
        _id(),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        _fk("session_id", "sessions", nullable=True),
        _fk("user_id", "users", nullable=True),
        _fk("project_id", "projects", nullable=True),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("result", JSONB, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("lease_owner", sa.String(128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_runs_session_id", "runs", ["session_id"])
    op.create_index("ix_runs_user_id", "runs", ["user_id"])
    op.create_index("ix_runs_project_id", "runs", ["project_id"])
    op.create_index("ix_runs_claim", "runs", ["status", "created_at"])
    op.create_index(
        "uq_runs_one_active_agent_run",
        "runs",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'agent' AND status IN ('queued', 'running')"),
    )

    op.create_table(
        "attachments",
        _id(),
        _fk("user_id", "users"),
        _fk("project_id", "projects"),
        _fk("session_id", "sessions", nullable=True),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
        *_timestamps(),
    )
    op.create_index("ix_attachments_user_id", "attachments", ["user_id"])
    op.create_index("ix_attachments_project_id", "attachments", ["project_id"])
    op.create_index("ix_attachments_session_id", "attachments", ["session_id"])

    # RAG: not ORM models (packages/rag owns access via raw SQL). The vector
    # dimension (384) is tied to BAAI/bge-small-en-v1.5.
    op.execute(
        """
        CREATE TABLE rag_documents (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            project_id   uuid NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            session_id   uuid REFERENCES sessions(id) ON DELETE SET NULL,
            filename     text NOT NULL,
            content_type text,
            source       text NOT NULL DEFAULT 'upload',
            -- queued | indexing | ready | failed
            status       text NOT NULL DEFAULT 'ready',
            progress     integer NOT NULL DEFAULT 0,
            error        text,
            num_chunks   integer NOT NULL DEFAULT 0,
            byte_size    integer,
            meta         jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at   timestamptz NOT NULL DEFAULT now(),
            updated_at   timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE rag_chunks (
            id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            document_id  uuid NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
            chunk_index  integer NOT NULL,
            content      text NOT NULL,
            token_count  integer,
            embedding    vector(384) NOT NULL,
            tsv          tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
            meta         jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at   timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX ix_rag_documents_scope ON rag_documents (user_id, project_id)")
    op.execute("CREATE INDEX ix_rag_documents_session_id ON rag_documents (session_id)")
    op.execute("CREATE INDEX ix_rag_chunks_document_id ON rag_chunks (document_id)")
    op.execute(
        "CREATE INDEX ix_rag_chunks_embedding_hnsw "
        "ON rag_chunks USING hnsw (embedding vector_cosine_ops)"
    )
    op.execute("CREATE INDEX ix_rag_chunks_tsv ON rag_chunks USING gin (tsv)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rag_chunks")
    op.execute("DROP TABLE IF EXISTS rag_documents")
    for table in ("attachments", "runs", "events", "sessions", "projects", "refresh_tokens",
                  "users"):
        op.drop_table(table)
