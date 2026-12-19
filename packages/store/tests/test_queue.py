"""The run queue and event log against real Postgres."""

from __future__ import annotations

import pytest
from sqlalchemy import select, update
from store import Lease, LeaseLost, Run, append_event, list_events
from store.models import AgentSession
from store.queue import (
    claim,
    enqueue,
    finish_agent_run,
    heartbeat,
    request_cancel,
    retry_later,
)


async def _expire(pg, run_id) -> None:  # type: ignore[no-untyped-def]
    async with pg() as db:
        await db.execute(
            update(Run).where(Run.id == run_id).values(lease_expires_at=Run.created_at)
        )
        await db.commit()


async def _claim(pg, owner: str, run_id):  # type: ignore[no-untyped-def]
    """Claim until we get ``run_id`` (other tests' rows may be queued too)."""
    async with pg() as db:
        run = await claim(db, owner, ["test_kind", "agent"])
        await db.commit()
    assert run is not None and run.id == run_id, "expected to claim our own run"
    return run


async def test_seq_is_gapless_per_session(pg, tenant) -> None:
    sid = await tenant.new_session(pg)
    async with pg() as db:
        for i in range(3):
            await append_event(db, sid, "user.message", {"content": str(i)})
        await db.commit()
        events = await list_events(db, sid)
        assert [e.seq for e in events] == [1, 2, 3]
        assert [e.seq for e in await list_events(db, sid, after=2)] == [3]
        assert (await db.get(AgentSession, sid)).last_seq == 3


async def test_one_active_agent_run_per_session(pg, tenant) -> None:
    sid = await tenant.new_session(pg)
    async with pg() as db:
        first = await enqueue(db, "agent", session_id=sid, user_id=tenant.user_id)
        second = await enqueue(db, "agent", session_id=sid, user_id=tenant.user_id)
        await db.commit()
    assert first is not None and second is None


@pytest.mark.usefixtures("tenant")
async def test_lease_takeover_and_stale_writer(pg, tenant) -> None:
    sid = await tenant.new_session(pg)
    async with pg() as db:
        run_id = await enqueue(db, "agent", session_id=sid, user_id=tenant.user_id)
        await db.commit()

    run = await _claim(pg, "runner-a", run_id)
    lease_a = Lease(run.id, "runner-a", run.attempt)
    async with pg() as db:
        await append_event(db, sid, "run.started", {}, run_id=run.id, lease=lease_a)
        await db.commit()

    # runner-a stalls; its lease expires and runner-b takes over.
    await _expire(pg, run_id)
    run_b = await _claim(pg, "runner-b", run_id)
    assert run_b.attempt == lease_a.attempt + 1
    lease_b = Lease(run.id, "runner-b", run_b.attempt)

    # The stale writer can't append, heartbeat or finish any more.
    async with pg() as db:
        with pytest.raises(LeaseLost):
            await append_event(db, sid, "assistant.message", {}, run_id=run.id, lease=lease_a)
    async with pg() as db:
        assert not (await heartbeat(db, lease_a)).alive
        assert (await heartbeat(db, lease_b)).alive
        await db.commit()


async def test_finish_rechecks_for_unseen_messages(pg, tenant) -> None:
    sid = await tenant.new_session(pg)
    async with pg() as db:
        await append_event(db, sid, "user.message", {"content": "one"})
        run_id = await enqueue(db, "agent", session_id=sid, user_id=tenant.user_id)
        await db.commit()
    run = await _claim(pg, "r", run_id)
    lease = Lease(run.id, "r", run.attempt)

    # The user sends a second message while the run is working.
    async with pg() as db:
        await append_event(db, sid, "user.message", {"content": "two"})
        assert await enqueue(db, "agent", session_id=sid) is None  # steers, no new run
        await db.commit()

    async with pg() as db:
        assert await finish_agent_run(db, lease, sid, 1, "succeeded") is None
        await db.rollback()
        event = await finish_agent_run(db, lease, sid, 2, "succeeded", reason="done")
        await db.commit()
    assert event is not None and event.type == "run.finished"
    async with pg() as db:
        assert (await db.get(Run, run_id)).status == "succeeded"
        assert (await db.get(AgentSession, sid)).status == "idle"
        # With the run finished, a new message queues a new run.
        assert await enqueue(db, "agent", session_id=sid) is not None
        await db.rollback()


async def test_cancel_queued_and_running_runs(pg, tenant) -> None:
    sid = await tenant.new_session(pg)
    async with pg() as db:
        run_id = await enqueue(db, "agent", session_id=sid, user_id=tenant.user_id)
        run = await request_cancel(db, sid)
        await db.commit()
    assert run is not None and run.status == "cancelled"  # never claimed

    async with pg() as db:
        run_id = await enqueue(db, "agent", session_id=sid, user_id=tenant.user_id)
        await db.commit()
    claimed = await _claim(pg, "r", run_id)
    async with pg() as db:
        await request_cancel(db, sid)
        await db.commit()
        beat = await heartbeat(db, Lease(claimed.id, "r", claimed.attempt))
        await db.commit()
    assert beat.alive and beat.cancel


async def test_retry_then_give_up(pg, tenant) -> None:
    async with pg() as db:
        run_id = await enqueue(db, "test_kind", user_id=tenant.user_id, max_attempts=2)
        await db.commit()
    for expected in ("queued", "failed"):
        run = await _claim(pg, "r", run_id)
        async with pg() as db:
            assert await retry_later(db, Lease(run.id, "r", run.attempt), "boom") == expected
            await db.commit()
    async with pg() as db:
        status = await db.scalar(select(Run.status).where(Run.id == run_id))
    assert status == "failed"


async def test_expired_leases_fail_after_max_attempts(pg, tenant) -> None:
    async with pg() as db:
        run_id = await enqueue(db, "test_kind", user_id=tenant.user_id, max_attempts=1)
        await db.commit()
    await _claim(pg, "r", run_id)
    await _expire(pg, run_id)
    async with pg() as db:
        again = await claim(db, "r2", ["test_kind"])
        await db.commit()
        assert again is None or again.id != run_id
        assert (await db.get(Run, run_id)).status == "failed"
