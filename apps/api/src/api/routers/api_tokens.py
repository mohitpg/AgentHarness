"""
/api-tokens — personal API tokens for the active project, used by external
A2A clients to call this platform at /a2a.

  GET    /api-tokens        my tokens in this project (not revoked)
  POST   /api-tokens        create one; the response is the only time the
                            token itself is shown
  DELETE /api-tokens/{id}   revoke it
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import get_db
from api.deps import Scope, get_scope
from api.models import ApiToken
from api.schemas.extensions import ApiTokenCreate, ApiTokenCreated, ApiTokenRead
from api.services.api_tokens import SHOWN_CHARS, hash_token, new_token

router = APIRouter()


@router.get("", response_model=list[ApiTokenRead])
async def list_tokens(
    scope: Scope = Depends(get_scope), db: AsyncSession = Depends(get_db)
) -> list[ApiToken]:
    result = await db.execute(
        select(ApiToken)
        .where(
            ApiToken.user_id == scope.user_id,
            ApiToken.project_id == scope.project_id,
            ApiToken.revoked_at.is_(None),
        )
        .order_by(ApiToken.created_at.desc())
    )
    return list(result.scalars().all())


@router.post("", response_model=ApiTokenCreated, status_code=status.HTTP_201_CREATED)
async def create_token(
    payload: ApiTokenCreate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> ApiTokenCreated:
    token = new_token()
    row = ApiToken(
        user_id=scope.user_id,
        project_id=scope.project_id,
        name=payload.name.strip(),
        token_hash=hash_token(token),
        prefix=token[:SHOWN_CHARS],
        expires_at=datetime.now(UTC) + timedelta(days=payload.expires_in_days)
        if payload.expires_in_days else None,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return ApiTokenCreated.model_validate({**ApiTokenRead.model_validate(row).model_dump(),
                                           "token": token})


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(
    token_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> None:
    row = await db.get(ApiToken, token_id)
    if row is None or (row.user_id, row.project_id) != (scope.user_id, scope.project_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Token not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        await db.commit()
