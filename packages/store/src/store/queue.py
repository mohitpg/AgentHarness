"""
The run queue: Postgres rows claimed with `FOR UPDATE SKIP LOCKED` under a lease.

  claim      a queued run, or a running one whose lease expired (its runner
             died); bumps `attempt`, so the old runner's appends fail
  heartbeat  extends the lease every ~15 s and reports cancel requests
  finish     ends the run, only if the caller still holds the lease

Agent runs finish through `finish_agent_run`, which locks the session row and
re-checks for user messages the loop hasn't seen. `POST /messages` appends its
message (taking the same row lock) and then tries to queue a run, which the
partial unique index turns into a no-op while one is active. Either the API
commits first, and the finishing runner sees the message and keeps going, or
the run finishes first, and the API's insert succeeds and queues a new run. No
message is left unanswered.

A run whose agent waited too long for an approval or an answer finishes as
`awaiting_input`: it frees its slot, and the session shows it is waiting. The
answer (POST /approvals or /messages) queues a new run, which rebuilds from the
log. The same row lock covers the race where the answer lands while the run is
parking: the finishing runner sees it and keeps going instead.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from store.events import Lease, append_event
from store.models import RUN_ACTIVE, AgentSession, Event, Run

LEASE_SECONDS = 60
HEARTBEAT_SECONDS = 15

_ACTIVE_AGENT_WHERE = text("kind = 'agent' AND status IN ('queued', 'running')")


async def enqueue(
    db: AsyncSession,
    kind: str,
    *,
    session_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    max_attempts: int = 3,
) -> uuid.UUID | None:
    """Queue a run. Returns its id, or None if an agent run is already active."""
    insert = pg_insert if db.bind.dialect.name == "postgresql" else sqlite_insert
    stmt = (
        insert(Run)
        .values(
            id=uuid.uuid4(),
            kind=kind,
            status="queued",
            session_id=session_id,
            user_id=user_id,
            project_id=project_id,
            payload=payload or {},
            max_attempts=max_attempts,
            attempt=0,
            cancel_requested=False,
        )
        .on_conflict_do_nothing(index_elements=["session_id"], index_where=_ACTIVE_AGENT_WHERE)
        .returning(Run.id)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def claim(db: AsyncSession, owner: str, kinds: list[str]) -> Run | None:
    """Claim the oldest claimable run of ``kinds`` for ``owner``. Caller commits.

    Runs whose lease expired too many times are failed here rather than retried
    forever (a run that crashes its runner every time).
    """
    while True:
        run = (
            await db.execute(
                select(Run)
                .where(
                    Run.kind.in_(kinds),
                    (Run.status == "queued")
                    | ((Run.status == "running") & (Run.lease_expires_at < func.now())),
                )
                .order_by(Run.created_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if run is None:
            return None
        if run.status == "running" and run.attempt >= run.max_attempts:
            run.status = "failed"
            run.error = f"lease expired {run.attempt} times; giving up"
            run.lease_owner = None
            run.finished_at = func.now()
            if run.session_id is not None:
                await set_session_status(db, run.session_id, "error")
            await db.flush()
            continue
        run.status = "running"
        run.attempt += 1
        run.lease_owner = owner
        run.lease_expires_at = func.now() + timedelta(seconds=LEASE_SECONDS)
        if run.started_at is None:
            run.started_at = func.now()
        if run.session_id is not None and run.kind == "agent":
            await set_session_status(db, run.session_id, "running")
        await db.flush()
        await db.refresh(run)
        return run


@dataclass(frozen=True)
class Beat:
    alive: bool  # False: the lease is gone, stop now
    cancel: bool  # True: the user asked to stop


async def heartbeat(db: AsyncSession, lease: Lease) -> Beat:
    cancel = (
        await db.execute(
            update(Run)
            .where(*_held(lease))
            .values(lease_expires_at=func.now() + timedelta(seconds=LEASE_SECONDS))
            .returning(Run.cancel_requested)
        )
    ).scalar_one_or_none()
    if cancel is None:
        return Beat(alive=False, cancel=False)
    return Beat(alive=True, cancel=bool(cancel))


def _held(lease: Lease) -> tuple[Any, ...]:
    return (
        Run.id == lease.run_id,
        Run.lease_owner == lease.owner,
        Run.attempt == lease.attempt,
        Run.status == "running",
    )


async def finish(
    db: AsyncSession,
    lease: Lease,
    status: str,
    *,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> bool:
    """End a run the caller holds. False if the lease was lost meanwhile."""
    done = await db.execute(
        update(Run)
        .where(*_held(lease))
        .values(
            status=status,
            result=result,
            error=error,
            lease_owner=None,
            lease_expires_at=None,
            finished_at=func.now(),
        )
        .returning(Run.id)
    )
    return done.scalar_one_or_none() is not None


async def retry_later(db: AsyncSession, lease: Lease, error: str) -> str:
    """Put a failed run back in the queue, or fail it once attempts run out.

    Returns "queued", "failed", or "lost" (the lease isn't ours any more).
    """
    run = await db.get(Run, lease.run_id, with_for_update=True)
    if run is None or run.lease_owner != lease.owner or run.attempt != lease.attempt:
        return "lost"
    if run.attempt >= run.max_attempts:
        await finish(db, lease, "failed", error=error)
        return "failed"
    run.status = "queued"
    run.error = error
    run.lease_owner = None
    run.lease_expires_at = None
    await db.flush()
    return "queued"


async def has_unseen_user_message(
    db: AsyncSession, session_id: uuid.UUID, seen_seq: int, *, approvals: bool = False
) -> bool:
    """A user message (or, with ``approvals``, an approval answer) past ``seen_seq``."""
    types = ["user.message", "approval.resolved"] if approvals else ["user.message"]
    return bool(
        await db.scalar(
            select(
                exists().where(
                    Event.session_id == session_id,
                    Event.seq > seen_seq,
                    Event.type.in_(types),
                )
            )
        )
    )


async def finish_agent_run(
    db: AsyncSession,
    lease: Lease,
    session_id: uuid.UUID,
    seen_seq: int,
    status: str,
    *,
    reason: str | None = None,
    error: str | None = None,
) -> Event | None:
    """Finish an agent run, unless a user message arrived that it hasn't seen.

    In one transaction: lock the session row, re-check for unseen messages,
    append `run.finished` (under the lease) and end the run. Returns that event,
    or None when the loop must keep going. Raises `LeaseLost` if the run was
    taken over. Cancelled and failed runs finish regardless; an unseen message
    then waits for the user's next message.
    """
    await db.execute(
        select(AgentSession.id).where(AgentSession.id == session_id).with_for_update()
    )
    if status in ("succeeded", "awaiting_input") and await has_unseen_user_message(
        db, session_id, seen_seq, approvals=status == "awaiting_input"
    ):
        return None
    payload: dict[str, Any] = {"status": status}
    if reason:
        payload["reason"] = reason
    if error:
        payload["error"] = error
    event = await append_event(
        db, session_id, "run.finished", payload, run_id=lease.run_id, lease=lease
    )
    await finish(db, lease, status, error=error)
    session_status = {"failed": "error", "awaiting_input": "awaiting_input"}.get(status, "idle")
    await set_session_status(db, session_id, session_status)
    return event


async def active_agent_run(db: AsyncSession, session_id: uuid.UUID) -> Run | None:
    return (
        await db.execute(
            select(Run).where(
                Run.session_id == session_id,
                Run.kind == "agent",
                Run.status.in_(RUN_ACTIVE),
            )
        )
    ).scalar_one_or_none()


async def request_cancel(db: AsyncSession, session_id: uuid.UUID) -> Run | None:
    """Flag the session's active agent run for cancellation.

    A run nobody has claimed yet is cancelled on the spot. Returns the run, or
    None when nothing was active.
    """
    run = await active_agent_run(db, session_id)
    if run is None:
        return None
    run.cancel_requested = True
    if run.status == "queued":
        run.status = "cancelled"
        run.finished_at = func.now()
        await set_session_status(db, session_id, "idle")
    await db.flush()
    return run


async def set_session_status(db: AsyncSession, session_id: uuid.UUID, status: str) -> None:
    await db.execute(
        update(AgentSession).where(AgentSession.id == session_id).values(status=status)
    )
