"""
/attachments — files attached to user messages.

  POST /attachments        stage a file; returns its id for the next message
  GET  /attachments/{id}    the bytes (message thumbnails)

The composer uploads as soon as a file is attached, then sends the ids with the
message. The runner reads the staged file for `view_image` or inline vision.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.config import get_settings
from api.db.session import get_db
from api.deps import Scope, get_current_user, get_scope, scoped_session_id
from api.models import Attachment, User
from api.services.staging import check_size, safe_name, staging_dir

router = APIRouter()


class AttachmentRead(BaseModel):
    id: uuid.UUID
    filename: str
    content_type: str
    byte_size: int


@router.post("", response_model=AttachmentRead, status_code=status.HTTP_201_CREATED)
async def upload_attachment(
    file: UploadFile = File(...),
    session_id: uuid.UUID | None = Form(default=None),
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> AttachmentRead:
    settings = get_settings()
    data = await file.read()
    check_size(data, settings.attachment_max_bytes)
    session_id = await scoped_session_id(db, scope, session_id)

    att_id = uuid.uuid4()
    filename = file.filename or "attachment"
    content_type = file.content_type or "application/octet-stream"
    path = staging_dir(settings.attachment_dir, "agentharness_attachments") / (
        f"{att_id}__{safe_name(filename)}"
    )
    path.write_bytes(data)
    db.add(
        Attachment(
            id=att_id,
            user_id=scope.user_id,
            project_id=scope.project_id,
            session_id=session_id,
            filename=filename,
            content_type=content_type,
            path=str(path),
            byte_size=len(data),
        )
    )
    await db.commit()
    return AttachmentRead(
        id=att_id, filename=filename, content_type=content_type, byte_size=len(data)
    )


@router.get("/{attachment_id}")
async def get_attachment(
    attachment_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    """Scoped by user (not project): it's the uploader's in whichever project."""
    att = await db.get(Attachment, attachment_id)
    if att is None or att.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found")
    if not Path(att.path).is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment file missing")
    return FileResponse(att.path, media_type=att.content_type, filename=att.filename)
