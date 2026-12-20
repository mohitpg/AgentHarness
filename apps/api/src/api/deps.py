"""
Auth dependencies — who is calling, and which project they're acting in.

The desktop calls with `Authorization: Bearer <access JWT>`. Every user-data
endpoint depends on `get_scope`, which resolves the `X-Project-Id` header to a
project the user owns. The session event stream is SSE over `fetch`, so it
carries the same headers as any other request.

External A2A clients call /a2a with `Authorization: Bearer <personal API
token>` instead (`get_token_scope`); the token names its project.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import get_db
from api.models import AgentSession, ApiToken, Project, User
from api.services.api_tokens import expired, hash_token, is_api_token
from api.services.tokens import InvalidTokenError, decode_access_token

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    user: User


@dataclass(frozen=True)
class Scope:
    user_id: uuid.UUID
    project_id: uuid.UUID


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"}
    )


async def get_principal(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> Principal:
    if creds is None or not creds.credentials:
        raise _unauthorized()
    try:
        user_id = decode_access_token(creds.credentials)
    except InvalidTokenError as exc:
        raise _unauthorized("Invalid or expired token") from exc
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized("Account not found or disabled")
    return Principal(user=user)


async def get_current_user(principal: Principal = Depends(get_principal)) -> User:
    return principal.user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_superuser:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admin only")
    return user


async def owned_project(
    db: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID
) -> Project | None:
    return (
        await db.execute(
            select(Project).where(Project.id == project_id, Project.owner_id == user_id)
        )
    ).scalar_one_or_none()


async def scoped_session(
    db: AsyncSession, scope: Scope, session_id: uuid.UUID
) -> AgentSession | None:
    return (
        await db.execute(
            select(AgentSession).where(
                AgentSession.id == session_id,
                AgentSession.user_id == scope.user_id,
                AgentSession.project_id == scope.project_id,
            )
        )
    ).scalar_one_or_none()


async def scoped_session_id(
    db: AsyncSession, scope: Scope, session_id: uuid.UUID | None
) -> uuid.UUID | None:
    """Keep an optional session link only if that session is in ``scope``."""
    if session_id is None:
        return None
    return session_id if await scoped_session(db, scope, session_id) is not None else None


async def get_scope(
    project_header: str | None = Header(default=None, alias="X-Project-Id"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Scope:
    if not project_header:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "X-Project-Id header required")
    try:
        project_id = uuid.UUID(project_header)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid X-Project-Id") from exc
    if await owned_project(db, user.id, project_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return Scope(user_id=user.id, project_id=project_id)


async def get_token_scope(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> Scope:
    """The user and project a personal API token acts as (for /a2a)."""
    token = creds.credentials if creds is not None else ""
    if not token or not is_api_token(token):
        raise _unauthorized("A personal API token is required")
    row = (
        await db.execute(select(ApiToken).where(ApiToken.token_hash == hash_token(token)))
    ).scalar_one_or_none()
    if row is None or row.revoked_at is not None or expired(row.expires_at):
        raise _unauthorized("Invalid, revoked or expired token")
    user = await db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise _unauthorized("Account not found or disabled")
    row.last_used_at = datetime.now(UTC)
    await db.commit()
    return Scope(user_id=row.user_id, project_id=row.project_id)
