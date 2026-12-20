"""GitHub installations, project repo access and permission rules

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20 00:00:00.000000

  github_installations          GitHub App installations a user has connected
  projects.installation_id      the installation that grants access to projects.repo
  projects.permission_rules     allow/ask/deny rules over the session's permission mode
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.add_column("projects", sa.Column("installation_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "projects",
        sa.Column(
            "permission_rules",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )

    op.create_table(
        "github_installations",
        sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("account_login", sa.String(255), nullable=False),
        sa.Column("account_type", sa.String(32), nullable=False, server_default="User"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_github_installations_user_id", "github_installations", ["user_id"])
    op.create_index(
        "ix_github_installations_installation_id", "github_installations", ["installation_id"]
    )
    op.create_index(
        "uq_github_installations_user_installation",
        "github_installations",
        ["user_id", "installation_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("github_installations")
    op.drop_column("projects", "permission_rules")
    op.drop_column("projects", "installation_id")
