"""
The session event log.

Appends are numbered per session by bumping `sessions.last_seq` under its row
lock, so concurrent writers (the API adding a user message, the runner adding
the agent's reply) serialize on the session and `seq` has no gaps.

A runner appends under its run's lease. The append takes a share lock on the
run row and checks that the lease owner and attempt still match, so a stalled
runner whose lease was taken over can't write: the takeover's UPDATE waits for
the stalled writer's transaction, and every append after it fails with
`LeaseLost`.

Publishing to Redis happens after commit (`EventWriter`), so a subscriber never
sees an event that later rolls back.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from schemas import SessionEvent
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from store.bus import EventBus
from store.models import AgentSession, Event, Run


class LeaseLost(Exception):
    """The run's lease belongs to someone else now; stop writing."""


@dataclass(frozen=True)
class Lease:
    run_id: uuid.UUID
    owner: str
    attempt: int


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


async def check_lease(db: AsyncSession, lease: Lease) -> None:
    found = await db.scalar(
        select(Run.id)
        .where(
            Run.id == lease.run_id,
            Run.lease_owner == lease.owner,
            Run.attempt == lease.attempt,
            Run.status == "running",
        )
        .with_for_update(read=True)
    )
    if found is None:
        raise LeaseLost(str(lease.run_id))


async def append_event(
    db: AsyncSession,
    session_id: uuid.UUID,
    type: str,
    payload: dict[str, Any],
    *,
    run_id: uuid.UUID | None = None,
    agent_id: str = "main",
    lease: Lease | None = None,
    usage: Usage | None = None,
) -> Event:
    """Append one event inside the caller's transaction. Caller commits."""
    if lease is not None:
        await check_lease(db, lease)
    values: dict[str, Any] = {"last_seq": AgentSession.last_seq + 1}
    if usage is not None:
        values |= {
            "input_tokens": AgentSession.input_tokens + usage.input_tokens,
            "output_tokens": AgentSession.output_tokens + usage.output_tokens,
            "cost_usd": AgentSession.cost_usd + Decimal(str(usage.cost_usd)),
        }
    seq = await db.scalar(
        update(AgentSession)
        .where(AgentSession.id == session_id)
        .values(**values)
        .returning(AgentSession.last_seq)
    )
    if seq is None:
        raise LookupError(f"session {session_id} not found")
    event = Event(
        session_id=session_id,
        seq=seq,
        run_id=run_id,
        agent_id=agent_id,
        type=type,
        payload=payload,
    )
    db.add(event)
    await db.flush()
    await db.refresh(event, ["created_at"])
    return event


async def list_events(
    db: AsyncSession,
    session_id: uuid.UUID,
    *,
    after: int = 0,
    limit: int | None = None,
) -> list[Event]:
    stmt = (
        select(Event)
        .where(Event.session_id == session_id, Event.seq > after)
        .order_by(Event.seq)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return list((await db.execute(stmt)).scalars().all())


def to_wire(event: Event) -> SessionEvent:
    return SessionEvent(
        session_id=str(event.session_id),
        seq=event.seq,
        run_id=str(event.run_id) if event.run_id else None,
        agent_id=event.agent_id,
        type=event.type,
        payload=event.payload,
        created_at=event.created_at,
    )


class EventWriter:
    """Append in its own transaction, then publish to the session's channel."""

    def __init__(self, factory: async_sessionmaker[AsyncSession], bus: EventBus) -> None:
        self._factory = factory
        self._bus = bus

    async def append(
        self,
        session_id: uuid.UUID,
        type: str,
        payload: dict[str, Any],
        *,
        run_id: uuid.UUID | None = None,
        agent_id: str = "main",
        lease: Lease | None = None,
        usage: Usage | None = None,
    ) -> SessionEvent:
        async with self._factory() as db:
            event = await append_event(
                db, session_id, type, payload,
                run_id=run_id, agent_id=agent_id, lease=lease, usage=usage,
            )
            wire = to_wire(event)
            await db.commit()
        await self._bus.publish(wire)
        return wire

    async def delta(
        self,
        session_id: uuid.UUID,
        type: str,
        payload: dict[str, Any],
        *,
        run_id: uuid.UUID | None = None,
        agent_id: str = "main",
    ) -> None:
        """Publish a live-only event (never stored)."""
        await self._bus.publish(
            SessionEvent(
                session_id=str(session_id),
                run_id=str(run_id) if run_id else None,
                agent_id=agent_id,
                type=type,
                payload=payload,
            )
        )
