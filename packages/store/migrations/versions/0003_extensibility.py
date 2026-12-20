"""MCP servers, external A2A agents, custom definitions and API tokens

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-20 00:00:00.000000

  mcp_servers     remote MCP servers per project (streamable HTTP, encrypted headers)
  a2a_agents      external agents the call_agent tool can reach
  definitions     custom subagents and skills defined in a project's settings
  api_tokens      personal tokens for the platform's /a2a endpoint
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def _id() -> sa.Column:
    return sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _owners() -> list[sa.Column]:
    return [
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"),
                  nullable=False),
    ]


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    ]


def _json_list(name: str) -> sa.Column:
    return sa.Column(name, JSONB, nullable=False, server_default=sa.text("'[]'::jsonb"))


def _owner_indexes(table: str) -> None:
    op.create_index(f"ix_{table}_user_id", table, ["user_id"])
    op.create_index(f"ix_{table}_project_id", table, ["project_id"])


def upgrade() -> None:
    op.create_table(
        "mcp_servers",
        _id(),
        *_owners(),
        sa.Column("name", sa.String(32), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("headers_encrypted", sa.Text(), nullable=True),
        _json_list("header_names"),
        _json_list("tool_allowlist"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
    )
    _owner_indexes("mcp_servers")
    op.create_index("uq_mcp_servers_project_name", "mcp_servers", ["project_id", "name"],
                    unique=True)

    op.create_table(
        "a2a_agents",
        _id(),
        *_owners(),
        sa.Column("name", sa.String(32), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("headers_encrypted", sa.Text(), nullable=True),
        _json_list("header_names"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
    )
    _owner_indexes("a2a_agents")
    op.create_index("uq_a2a_agents_project_name", "a2a_agents", ["project_id", "name"],
                    unique=True)

    op.create_table(
        "definitions",
        _id(),
        *_owners(),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("config", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
    )
    _owner_indexes("definitions")
    op.create_index("uq_definitions_project_kind_name", "definitions",
                    ["project_id", "kind", "name"], unique=True)

    op.create_table(
        "api_tokens",
        _id(),
        *_owners(),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
    )
    _owner_indexes("api_tokens")
    op.create_index("ix_api_tokens_token_hash", "api_tokens", ["token_hash"], unique=True)


def downgrade() -> None:
    op.drop_table("api_tokens")
    op.drop_table("definitions")
    op.drop_table("a2a_agents")
    op.drop_table("mcp_servers")
