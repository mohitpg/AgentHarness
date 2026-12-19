"""/sessions: messages, steering, interrupt, attachments and the event stream."""

from __future__ import annotations

import asyncio
import json
import uuid

import fakeredis.aioredis
import pytest
from api.main import app
from api.models import Attachment, Project, Run, User
from api.routers import sessions as sessions_router
from httpx import ASGITransport, AsyncClient
from schemas import SessionEvent, session_channel
from sqlalchemy import select
from store import list_events


@pytest.fixture
async def client(db_factory, bus):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


@pytest.fixture
async def scope(auth, db_factory):
    user = auth.make_user()
    async with db_factory() as db:
        db.add(User(id=user.id, email=user.email))
        project = Project(owner_id=user.id, name="p")
        db.add(project)
        await db.commit()
        pid = project.id
    return auth.as_user(user, pid)


async def _runs(factory, sid) -> list[Run]:  # type: ignore[no-untyped-def]
    async with factory() as db:
        return list((await db.execute(select(Run).where(Run.session_id == sid))).scalars())


async def test_first_message_creates_the_session_and_queues_a_run(
    client, scope, db_factory, bus
):
    sid = uuid.uuid4()
    resp = await client.post(f"/sessions/{sid}/messages", json={"content": "Plan a trip\nto Goa"})
    assert resp.status_code == 202
    body = resp.json()
    assert body["seq"] == 1 and body["run_id"] is not None

    session = (await client.get(f"/sessions/{sid}")).json()
    assert session["title"] == "Plan a trip" and session["status"] == "running"
    [published] = bus.published
    assert published.type == "user.message" and published.seq == 1

    # A second message while the run is active steers it: no new run.
    resp = await client.post(f"/sessions/{sid}/messages", json={"content": "and Kerala"})
    assert resp.json() == {"seq": 2, "run_id": None}
    assert len(await _runs(db_factory, sid)) == 1


async def test_empty_messages_are_rejected(client, scope):
    resp = await client.post(f"/sessions/{uuid.uuid4()}/messages", json={"content": "  "})
    assert resp.status_code == 422


async def test_interrupt_a_queued_run_finishes_it(client, scope, db_factory, bus):
    sid = uuid.uuid4()
    await client.post(f"/sessions/{sid}/messages", json={"content": "hi"})
    resp = await client.post(f"/sessions/{sid}/interrupt")
    assert resp.status_code == 200 and resp.json()["run_id"] is not None

    [run] = await _runs(db_factory, sid)
    assert run.status == "cancelled" and run.cancel_requested
    assert bus.published[-1].type == "run.finished"
    assert (await client.get(f"/sessions/{sid}")).json()["status"] == "idle"
    # Nothing active any more.
    assert (await client.post(f"/sessions/{sid}/interrupt")).json() == {"run_id": None}


async def test_interrupt_a_running_run_signals_the_runner(client, scope, db_factory, bus):
    sid = uuid.uuid4()
    await client.post(f"/sessions/{sid}/messages", json={"content": "hi"})
    async with db_factory() as db:
        run = (await db.execute(select(Run))).scalar_one()
        run.status = "running"
        await db.commit()
    await client.post(f"/sessions/{sid}/interrupt")
    assert bus.cancels == [str(run.id)]


async def test_attachments_must_be_the_callers(client, scope, db_factory, auth):
    upload = await client.post(
        "/attachments", files={"file": ("cat.png", b"\x89PNG...", "image/png")}
    )
    assert upload.status_code == 201
    att_id = upload.json()["id"]

    sid = uuid.uuid4()
    resp = await client.post(
        f"/sessions/{sid}/messages", json={"content": "", "attachment_ids": [att_id]}
    )
    assert resp.status_code == 202
    async with db_factory() as db:
        [event] = await list_events(db, sid)
        assert event.payload["attachments"][0]["filename"] == "cat.png"
        att = await db.get(Attachment, uuid.UUID(att_id))
        assert att.session_id == sid
    assert (await client.get(f"/sessions/{sid}")).json()["title"] == "cat.png"

    # Someone else can't send it, or use it in another session.
    other = await client.post(
        f"/sessions/{uuid.uuid4()}/messages", json={"content": "x", "attachment_ids": [att_id]}
    )
    assert other.status_code == 404
    auth.as_user(auth.make_user())
    assert (await client.get(f"/attachments/{att_id}")).status_code == 404


class _Request:
    def __init__(self) -> None:
        self.disconnected = False

    async def is_disconnected(self) -> bool:
        return self.disconnected


async def test_event_stream_replays_then_tails_without_gaps_or_duplicates(
    client, scope, db_factory, monkeypatch
):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(sessions_router, "redis_client", redis)
    sid = uuid.uuid4()
    await client.post(f"/sessions/{sid}/messages", json={"content": "one"})
    await client.post(f"/sessions/{sid}/messages", json={"content": "two"})

    request = _Request()
    stream = sessions_router._event_stream(request, sid, after=1)  # type: ignore[arg-type]
    first = await anext(stream)
    assert json.loads(first.split("data: ", 1)[1])["seq"] == 2  # replay skips seq 1

    async def publish(event: SessionEvent) -> None:
        await redis.publish(session_channel(str(sid)), event.model_dump_json())

    async def feed() -> None:
        await asyncio.sleep(0.05)
        # A duplicate of a replayed event, a live delta, then seq 4 with seq 3
        # missing from Redis (it must come from Postgres).
        await publish(SessionEvent(session_id=str(sid), seq=2, type="user.message"))
        await publish(SessionEvent(session_id=str(sid), type="assistant.delta",
                                   payload={"text": "hi"}))
        async with db_factory() as db:
            from store import append_event

            await append_event(db, sid, "assistant.message", {"content": "x"})
            ev4 = await append_event(db, sid, "run.finished", {"status": "succeeded"})
            await db.commit()
        await publish(SessionEvent(session_id=str(sid), seq=ev4.seq, type="run.finished"))

    feeder = asyncio.create_task(feed())
    got = []
    async for chunk in stream:
        if chunk.startswith(":"):
            continue
        got.append(json.loads(chunk.split("data: ", 1)[1]))
        if len(got) == 3:
            request.disconnected = True
            break
    await feeder
    await stream.aclose()

    assert [(e["type"], e["seq"]) for e in got] == [
        ("assistant.delta", None), ("assistant.message", 3), ("run.finished", 4)]
