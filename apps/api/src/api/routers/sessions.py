"""
/sessions — agent sessions, scoped to the caller's active project.

  GET    /sessions                    list (most recently active first)
  POST   /sessions                    create (idempotent on a client-chosen id)
  GET    /sessions/{id}               one session
  PATCH  /sessions/{id}               rename / change model / permission mode
  DELETE /sessions/{id}               delete it, its log, runs and attachments
  POST   /sessions/{id}/messages      append a user message; queue a run if none
                                      is active (an active run picks it up
                                      between steps: steering)
  POST   /sessions/{id}/interrupt     stop the active run
  POST   /sessions/{id}/approvals/{call_id}
                                      allow or deny a tool call the agent is
                                      waiting on (re-queues a parked run)
  POST   /sessions/{id}/git/notify    the desktop pushed to the session branch;
                                      the running agent merges between steps
  GET    /sessions/{id}/diff          the session branch against its base
                                      (the Changes panel)
  GET    /sessions/{id}/events?after  SSE: replay the log after `after`, then
                                      tail live events

Sessions in a project linked to a GitHub repo work on the branch
`agentharness/<session id>`, based on the project's default branch.

A turn no longer lives in a socket: runs execute on the runner, so closing the
desktop doesn't stop them, and reopening replays whatever happened meanwhile.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from github_app import GitHubError
from schemas import EventType, SessionEvent, session_channel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from store import EventBus, append_event, list_events, to_wire
from store.queue import enqueue, request_cancel, set_session_status

from api.config import get_settings
from api.db.redis import redis_client
from api.db.session import AsyncSessionLocal, get_db
from api.deps import Scope, get_scope, scoped_session
from api.models import AgentSession, Attachment, Event, Project
from api.schemas.sessions import (
    ApprovalAccepted,
    ApprovalAnswer,
    GitNotify,
    InterruptResult,
    MessageAccepted,
    MessageCreate,
    SessionCreate,
    SessionDiff,
    SessionRead,
    SessionUpdate,
    diff_files,
)
from api.services.github import get_github
from api.services.staging import remove_files

logger = logging.getLogger(__name__)
router = APIRouter()


def get_bus() -> EventBus:
    return EventBus(redis_client)


async def _get(db: AsyncSession, scope: Scope, session_id: uuid.UUID) -> AgentSession:
    session = await scoped_session(db, scope, session_id)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
    return session


async def _new_session(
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


def _title_from(content: str, attachments: list[Attachment]) -> str:
    line = content.strip().splitlines()[0] if content.strip() else ""
    if line:
        return line[:60]
    return attachments[0].filename[:60] if attachments else "New session"


@router.get("", response_model=list[SessionRead])
async def list_sessions(
    scope: Scope = Depends(get_scope), db: AsyncSession = Depends(get_db)
) -> list[AgentSession]:
    result = await db.execute(
        select(AgentSession)
        .where(AgentSession.user_id == scope.user_id, AgentSession.project_id == scope.project_id)
        .order_by(AgentSession.updated_at.desc())
    )
    return list(result.scalars().all())


@router.post("", response_model=SessionRead, status_code=status.HTTP_201_CREATED)
async def create_session(
    payload: SessionCreate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> AgentSession:
    if payload.id is not None:
        existing = await db.get(AgentSession, payload.id)
        if existing is not None:
            if (existing.user_id, existing.project_id) != (scope.user_id, scope.project_id):
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
            return existing
    session = await _new_session(
        db, scope, payload.id or uuid.uuid4(),
        title=payload.title, model=payload.model, permission_mode=payload.permission_mode,
    )
    await db.commit()
    await db.refresh(session)
    return session


@router.get("/{session_id}", response_model=SessionRead)
async def get_session(
    session_id: uuid.UUID, scope: Scope = Depends(get_scope), db: AsyncSession = Depends(get_db)
) -> AgentSession:
    return await _get(db, scope, session_id)


@router.patch("/{session_id}", response_model=SessionRead)
async def update_session(
    session_id: uuid.UUID,
    payload: SessionUpdate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> AgentSession:
    session = await _get(db, scope, session_id)
    if payload.title is not None:
        session.title = payload.title.strip() or session.title
    if payload.model is not None:
        session.model = payload.model.strip() or None
    if payload.permission_mode is not None:
        # Takes effect from the next run (or the next step of a parked one).
        session.permission_mode = payload.permission_mode
    await db.commit()
    await db.refresh(session)
    return session


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    bus: EventBus = Depends(get_bus),
) -> None:
    session = await _get(db, scope, session_id)
    run = await request_cancel(db, session_id)
    paths = (
        await db.execute(select(Attachment.path).where(Attachment.session_id == session_id))
    ).scalars().all()
    sandbox_id = session.sandbox_id
    await db.delete(session)  # events, runs and attachment rows cascade
    if sandbox_id:
        # The API can't reach the sandbox backend; a runner removes it.
        await enqueue(db, "sandbox_gc", user_id=scope.user_id,
                      payload={"sandbox_id": sandbox_id}, max_attempts=5)
    await db.commit()
    remove_files(paths)
    if run is not None:
        # The runner's next append fails its lease check (the run row is gone);
        # the signal just makes it stop sooner.
        await bus.publish_cancel(str(run.id))


@router.post(
    "/{session_id}/messages",
    response_model=MessageAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def post_message(
    session_id: uuid.UUID,
    payload: MessageCreate,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    bus: EventBus = Depends(get_bus),
) -> MessageAccepted:
    if not payload.content.strip() and not payload.attachment_ids:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Message is empty")

    session = await scoped_session(db, scope, session_id)
    if session is None:
        if await db.get(AgentSession, session_id) is not None:  # someone else's id
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found")
        # First message of a draft: the session comes into being with it.
        session = await _new_session(
            db, scope, session_id, model=payload.model, permission_mode=payload.permission_mode
        )

    attachments: list[Attachment] = []
    if payload.attachment_ids:
        attachments = list(
            (
                await db.execute(
                    select(Attachment).where(
                        Attachment.id.in_(payload.attachment_ids),
                        Attachment.user_id == scope.user_id,
                        Attachment.project_id == scope.project_id,
                    )
                )
            ).scalars()
        )
        usable = [a for a in attachments if a.session_id in (None, session_id)]
        if len(usable) != len(set(payload.attachment_ids)):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found")
        for att in usable:
            att.session_id = session_id

    if not session.title:
        session.title = _title_from(payload.content, attachments)
    event = await append_event(
        db,
        session_id,
        EventType.USER_MESSAGE,
        {
            "content": payload.content,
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
    wire = to_wire(event)
    await db.commit()
    await bus.publish(wire)
    return MessageAccepted(seq=event.seq, run_id=run_id)


@router.post("/{session_id}/interrupt", response_model=InterruptResult)
async def interrupt(
    session_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    bus: EventBus = Depends(get_bus),
) -> InterruptResult:
    session = await _get(db, scope, session_id)
    run = await request_cancel(db, session_id)
    if run is None:
        parked = None
        if session.status == "awaiting_input":
            # Parked on a question or an approval: stop waiting. The pending
            # call is answered "superseded" when the next message runs.
            await set_session_status(db, session_id, "idle")
            parked = await append_event(
                db, session_id, EventType.RUN_FINISHED,
                {"status": "cancelled", "reason": "cancelled"},
            )
        await db.commit()
        if parked is not None:
            await bus.publish(to_wire(parked))
        return InterruptResult(run_id=None)
    finished = None
    if run.status == "cancelled":
        # Nobody had claimed it, so no runner will report the end.
        finished = await append_event(
            db, session_id, EventType.RUN_FINISHED,
            {"status": "cancelled", "reason": "cancelled"}, run_id=run.id,
        )
    await db.commit()
    if finished is not None:
        await bus.publish(to_wire(finished))
    else:
        await bus.publish_cancel(str(run.id))
    return InterruptResult(run_id=run.id)


async def _calls_with(db: AsyncSession, session_id: uuid.UUID, types: list[str]) -> list[Event]:
    return list(
        (
            await db.execute(
                select(Event).where(Event.session_id == session_id, Event.type.in_(types))
            )
        ).scalars()
    )


@router.post("/{session_id}/approvals/{call_id}", response_model=ApprovalAccepted)
async def answer_approval(
    session_id: uuid.UUID,
    call_id: str,
    payload: ApprovalAnswer,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    bus: EventBus = Depends(get_bus),
) -> ApprovalAccepted:
    await _get(db, scope, session_id)
    related = [
        e for e in await _calls_with(
            db, session_id,
            [EventType.APPROVAL_REQUESTED, EventType.APPROVAL_RESOLVED, EventType.TOOL_RESULT],
        )
        if str(e.payload.get("call_id")) == call_id
    ]
    if not any(e.type == EventType.APPROVAL_REQUESTED for e in related):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No approval is waiting for that call")
    if any(e.type != EventType.APPROVAL_REQUESTED for e in related):
        raise HTTPException(status.HTTP_409_CONFLICT, "That call was already answered")
    event = await append_event(
        db, session_id, EventType.APPROVAL_RESOLVED,
        {"call_id": call_id, "decision": payload.decision, "remember": payload.remember},
    )
    # A live run picks the answer up within a second; a parked one needs a new run.
    run_id = await enqueue(
        db, "agent", session_id=session_id, user_id=scope.user_id, project_id=scope.project_id
    )
    if run_id is not None:
        await set_session_status(db, session_id, "running")
    wire = to_wire(event)
    await db.commit()
    await bus.publish(wire)
    return ApprovalAccepted(seq=event.seq, run_id=run_id)


@router.post("/{session_id}/git/notify", status_code=status.HTTP_202_ACCEPTED)
async def git_notify(
    session_id: uuid.UUID,
    payload: GitNotify,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    bus: EventBus = Depends(get_bus),
) -> dict[str, int]:
    """Record that the user pushed. A running agent merges it before its next
    step; an idle session merges it when the next run starts."""
    session = await _get(db, scope, session_id)
    if not session.work_branch:
        raise HTTPException(status.HTTP_409_CONFLICT, "This session has no branch")
    event = await append_event(
        db, session_id, EventType.GIT_UPDATED,
        {"branch": session.work_branch, "sha": payload.sha, "source": "desktop"},
    )
    wire = to_wire(event)
    await db.commit()
    await bus.publish(wire)
    return {"seq": event.seq}


@router.get("/{session_id}/diff", response_model=SessionDiff)
async def session_diff(
    session_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> SessionDiff:
    """What the session branch changes, as pushed to GitHub (the agent pushes at
    the end of every run, and when it opens a PR)."""
    session = await _get(db, scope, session_id)
    project = await db.get(Project, session.project_id)
    base, head = session.base_branch, session.work_branch
    if project is None or not project.repo or not base or not head:
        return SessionDiff(base=base, head=head, note="This session has no repository.")
    github = get_github()
    if not github.configured or project.installation_id is None:
        return SessionDiff(base=base, head=head, note="GitHub isn't set up for this project.")
    try:
        data = await github.compare(project.installation_id, project.repo, base, head)
    except GitHubError as exc:
        if exc.status == 404:
            return SessionDiff(base=base, head=head, note="No changes pushed yet.")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return SessionDiff(
        base=base,
        head=head,
        ahead_by=int(data.get("ahead_by") or 0),
        behind_by=int(data.get("behind_by") or 0),
        html_url=data.get("html_url"),
        files=diff_files(list(data.get("files") or [])),
    )


@router.get("/{session_id}/events")
async def stream_events(
    session_id: uuid.UUID,
    request: Request,
    after: int = Query(0, ge=0),
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    await _get(db, scope, session_id)
    return StreamingResponse(
        _event_stream(request, session_id, after),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _sse(event: SessionEvent) -> str:
    head = f"id: {event.seq}\n" if event.seq is not None else ""
    return f"{head}data: {event.model_dump_json()}\n\n"


async def _replay(session_id: uuid.UUID, after: int, upto: int | None = None) -> list[SessionEvent]:
    async with AsyncSessionLocal() as db:
        events = [to_wire(e) for e in await list_events(db, session_id, after=after)]
    return [e for e in events if upto is None or (e.seq or 0) <= upto]


async def _event_stream(
    request: Request, session_id: uuid.UUID, after: int
) -> AsyncIterator[str]:
    """Subscribe first, then replay, then tail, de-duplicating by `seq`.

    Subscribing before the replay means nothing committed in between is missed;
    anything both replayed and received live is dropped by `seq`. A gap in the
    live stream (a dropped Redis message) is filled from Postgres.
    """
    keepalive = get_settings().sse_keepalive_seconds
    pubsub = redis_client.pubsub()
    live = True
    try:
        await pubsub.subscribe(session_channel(str(session_id)))
    except Exception:
        logger.warning("Redis unavailable; /events falls back to polling", exc_info=True)
        live = False

    last = after
    try:
        for event in await _replay(session_id, last):
            last = event.seq or last
            yield _sse(event)

        idle = 0.0
        while not await request.is_disconnected():
            if not live:
                await asyncio.sleep(1.0)
                idle += 1.0
                for event in await _replay(session_id, last):
                    last = event.seq or last
                    idle = 0.0
                    yield _sse(event)
                if idle >= keepalive:
                    idle = 0.0
                    yield ": keepalive\n\n"
                continue

            try:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=keepalive
                )
            except Exception:
                logger.warning("Redis subscription dropped; polling instead", exc_info=True)
                live = False
                continue
            if message is None:
                yield ": keepalive\n\n"
                continue
            try:
                event = SessionEvent.model_validate_json(message["data"])
            except ValueError:
                continue
            if event.seq is None:  # live-only delta
                yield _sse(event)
                continue
            if event.seq <= last:
                continue
            if event.seq > last + 1:
                for missed in await _replay(session_id, last, upto=event.seq - 1):
                    last = missed.seq or last
                    yield _sse(missed)
            last = event.seq
            yield _sse(event)
    finally:
        with contextlib.suppress(Exception):
            await pubsub.aclose()
