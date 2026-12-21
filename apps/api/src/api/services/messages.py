"""
Creating sessions and accepting user messages, shared by /sessions (the
desktop) and /a2a (external A2A clients).

A message is appended to the log as `user.message`, and a run is queued if
none is active for the session; an active run picks the message up between
steps (steering). The caller commits and publishes the returned event.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta

from fastapi import HTTPException, status
from schemas import EventType
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from store import append_event
from store.queue import enqueue, set_session_status

from api.config import get_settings
from api.deps import Scope, scoped_session
from api.models import AgentSession, Attachment, Event, Project


async def new_session(
    db: AsyncSession,
    scope: Scope,
    session_id: uuid.UUID,
    *,
    title: str | None = None,
    model: str | None = None,
    permission_mode: str | None = None,
) -> AgentSession:
    """A new session row; in a repo project it gets its own work branch."""
    project = await db.get(Project, scope.project_id)
    session = AgentSession(
        id=session_id,
        user_id=scope.user_id,
        project_id=scope.project_id,
        title=title,
        model=(model or "").strip() or None,
        permission_mode=permission_mode or "auto",
    )
    if project is not None and project.repo:
        session.base_branch = project.default_branch or "main"
        session.work_branch = f"agentharness/{session_id}"
    db.add(session)
    await db.flush()
    return session


def title_from(content: str, attachments: Sequence[Attachment] = ()) -> str:
    line = content.strip().splitlines()[0] if content.strip() else ""
    if line:
        return line[:60]
    return attachments[0].filename[:60] if attachments else "New session"


SPEND_WINDOW = timedelta(days=30)


async def check_spend_limit(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Refuse new work once the user's model spend reaches USER_SPEND_LIMIT_USD.

    Spend is the cost of the user's sessions active in the last 30 days. It
    over-counts a long session's older cost, which errs on the safe side.
    """
    limit = get_settings().user_spend_limit_usd
    if limit <= 0:
        return
    spent = await db.scalar(
        select(func.coalesce(func.sum(AgentSession.cost_usd), 0)).where(
            AgentSession.user_id == user_id,
            AgentSession.updated_at >= func.now() - SPEND_WINDOW,
        )
    )
    if float(spent or 0) >= limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Spend limit reached: ${float(spent or 0):.2f} of ${limit:.2f} in the last 30 days",
        )


async def submit_message(
    db: AsyncSession,
    scope: Scope,
    session_id: uuid.UUID,
    content: str,
    *,
    attachment_ids: Sequence[uuid.UUID] = (),
    model: str | None = None,
    permission_mode: str | None = None,
) -> tuple[Event, uuid.UUID | None]:
    """Append a user message (creating the session if it's new) and queue a
    run. Returns the event and the queued run's id (None: a run was active)."""
    await check_spend_limit(db, scope.user_id)
    session = await scoped_session(db, scope, session_id)
    if session is None:
        if await db.get(AgentSession, session_id) is not None:  # someone else's id
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
        # First message of a draft: the session comes into being with it.
        session = await new_session(
            db, scope, session_id, model=model, permission_mode=permission_mode
        )

    attachments: list[Attachment] = []
    if attachment_ids:
        attachments = list(
            (
                await db.execute(
                    select(Attachment).where(
                        Attachment.id.in_(attachment_ids),
                        Attachment.user_id == scope.user_id,
                        Attachment.project_id == scope.project_id,
                    )
                )
            ).scalars()
        )
        usable = [a for a in attachments if a.session_id in (None, session_id)]
        if len(usable) != len(set(attachment_ids)):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found")
        for att in usable:
            att.session_id = session_id

    if not session.title:
        session.title = title_from(content, attachments)
    event = await append_event(
        db,
        session_id,
        EventType.USER_MESSAGE,
        {
            "content": content,
            "attachments": [
                {"id": str(a.id), "filename": a.filename, "content_type": a.content_type}
                for a in attachments
            ],
        },
    )
    run_id = await enqueue(
        db, "agent", session_id=session_id, user_id=scope.user_id, project_id=scope.project_id
    )
    if run_id is not None:
        await set_session_status(db, session_id, "running")
    return event, run_id
