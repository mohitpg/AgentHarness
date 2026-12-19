"""
Per-user / per-project isolation for /projects and /sessions.

In-memory SQLite; the `auth` fixture stands in for the signed-in user. Every
check here is "the other tenant gets a 404 / empty list".
"""

from __future__ import annotations

import uuid

import pytest
from api.main import app
from api.models import AgentSession, Project, User
from httpx import ASGITransport, AsyncClient
from store import append_event


@pytest.fixture
async def client(db_factory, bus):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def _tenant(factory, user: User) -> uuid.UUID:
    async with factory() as db:
        db.add(User(id=user.id, email=user.email))
        project = Project(owner_id=user.id, name="p")
        db.add(project)
        await db.commit()
        return project.id


async def _session(factory, user_id, project_id) -> uuid.UUID:
    async with factory() as db:
        s = AgentSession(user_id=user_id, project_id=project_id, title="chat")
        db.add(s)
        await db.flush()
        await append_event(db, s.id, "user.message", {"content": "secret"})
        await db.commit()
        return s.id


async def test_projects_are_per_user(client, auth, db_factory):
    alice, bob = auth.make_user(), auth.make_user()
    await _tenant(db_factory, alice)
    await _tenant(db_factory, bob)

    auth.as_user(alice)
    assert (await client.post("/projects", json={"name": "Mine"})).status_code == 201
    names = [p["name"] for p in (await client.get("/projects")).json()]
    auth.as_user(bob)
    assert "Mine" not in [p["name"] for p in (await client.get("/projects")).json()]
    assert "Mine" in names


async def test_cannot_delete_last_project(client, auth, db_factory):
    alice = auth.make_user()
    pid = await _tenant(db_factory, alice)
    auth.as_user(alice, pid)
    assert (await client.delete(f"/projects/{pid}")).status_code == 409


async def test_sessions_are_scoped_to_user_and_project(client, auth, db_factory):
    alice, bob = auth.make_user(), auth.make_user()
    a_project = await _tenant(db_factory, alice)
    await _tenant(db_factory, bob)
    sid = await _session(db_factory, alice.id, a_project)

    auth.as_user(alice, a_project)
    assert [s["id"] for s in (await client.get("/sessions")).json()] == [str(sid)]

    for user, project in ((bob, None), (alice, uuid.uuid4())):
        auth.as_user(user, project)
        assert (await client.get("/sessions")).json() == []
        assert (await client.get(f"/sessions/{sid}")).status_code == 404
        assert (await client.get(f"/sessions/{sid}/events")).status_code == 404
        resp = await client.post(f"/sessions/{sid}/messages", json={"content": "hi"})
        assert resp.status_code == 404
        assert (await client.post(f"/sessions/{sid}/interrupt")).status_code == 404
        assert (await client.delete(f"/sessions/{sid}")).status_code == 404


async def test_missing_project_header_is_rejected(client, auth):
    from api.deps import get_scope

    auth.as_user(auth.make_user())
    app.dependency_overrides.pop(get_scope, None)
    assert (await client.get("/sessions")).status_code == 400
