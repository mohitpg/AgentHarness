"""Repo sessions: branches, approvals, git notifications, permission mode."""

from __future__ import annotations

import uuid

import pytest
from api.main import app
from api.models import AgentSession, Project, Run, User
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from store import append_event, list_events


@pytest.fixture
async def client(db_factory, bus):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


@pytest.fixture
async def scope(auth, db_factory):
    user = auth.make_user()
    async with db_factory() as db:
        db.add(User(id=user.id, email=user.email))
        project = Project(owner_id=user.id, name="p", repo="octo/app", default_branch="trunk",
                          installation_id=42)
        db.add(project)
        await db.commit()
        pid = project.id
    return auth.as_user(user, pid)


async def test_sessions_in_a_repo_project_get_their_own_branch(client, scope):
    sid = uuid.uuid4()
    resp = await client.post(
        f"/sessions/{sid}/messages",
        json={"content": "fix it", "permission_mode": "plan", "model": "x/y"},
    )
    assert resp.status_code == 202
    session = (await client.get(f"/sessions/{sid}")).json()
    assert session["work_branch"] == f"agentharness/{sid}"
    assert session["base_branch"] == "trunk"
    assert session["permission_mode"] == "plan" and session["model"] == "x/y"

    patched = await client.patch(f"/sessions/{sid}", json={"permission_mode": "ask"})
    assert patched.json()["permission_mode"] == "ask"
    bad = await client.patch(f"/sessions/{sid}", json={"permission_mode": "yolo"})
    assert bad.status_code == 422


async def _park(db_factory, sid: uuid.UUID) -> None:
    """Make the session look like its run parked waiting for approval of c1."""
    async with db_factory() as db:
        run = (await db.execute(select(Run).where(Run.session_id == sid))).scalar_one()
        run.status = "awaiting_input"
        session = await db.get(AgentSession, sid)
        session.status = "awaiting_input"
        await append_event(db, sid, "approval.requested",
                           {"call_id": "c1", "name": "bash", "arguments": "{}", "reason": ""})
        await db.commit()


async def test_answering_an_approval_requeues_a_parked_run(client, scope, db_factory, bus):
    sid = uuid.uuid4()
    await client.post(f"/sessions/{sid}/messages", json={"content": "go"})
    await _park(db_factory, sid)

    resp = await client.post(f"/sessions/{sid}/approvals/c1",
                             json={"decision": "allow", "remember": True})
    assert resp.status_code == 200 and resp.json()["run_id"] is not None
    assert bus.published[-1].type == "approval.resolved"
    assert bus.published[-1].payload == {"call_id": "c1", "decision": "allow", "remember": True}
    assert (await client.get(f"/sessions/{sid}")).json()["status"] == "running"

    again = await client.post(f"/sessions/{sid}/approvals/c1", json={"decision": "deny"})
    assert again.status_code == 409
    unknown = await client.post(f"/sessions/{sid}/approvals/nope", json={"decision": "deny"})
    assert unknown.status_code == 404


async def test_interrupting_a_parked_session_makes_it_idle(client, scope, db_factory, bus):
    sid = uuid.uuid4()
    await client.post(f"/sessions/{sid}/messages", json={"content": "go"})
    await _park(db_factory, sid)

    resp = await client.post(f"/sessions/{sid}/interrupt")
    assert resp.json() == {"run_id": None}
    assert (await client.get(f"/sessions/{sid}")).json()["status"] == "idle"
    assert bus.published[-1].type == "run.finished"


async def test_git_notify_records_the_push(client, scope, db_factory):
    sid = uuid.uuid4()
    await client.post(f"/sessions/{sid}/messages", json={"content": "go"})
    resp = await client.post(f"/sessions/{sid}/git/notify", json={"sha": "abc123"})
    assert resp.status_code == 202
    async with db_factory() as db:
        last = (await list_events(db, sid))[-1]
    assert last.type == "git.updated"
    assert last.payload == {"branch": f"agentharness/{sid}", "sha": "abc123",
                            "source": "desktop"}


async def test_projects_expose_repo_settings(client, scope):
    [project] = (await client.get("/projects")).json()
    assert project["repo"] == "octo/app" and project["network_mode"] == "allowlist"
    resp = await client.patch(
        f"/projects/{project['id']}",
        json={"permission_rules": [{"tool": "bash", "action": "ask", "pattern": "git push*"}],
              "network_mode": "full", "instructions": "  be brief  "},
    )
    body = resp.json()
    assert body["permission_rules"] == [{"tool": "bash", "action": "ask", "pattern": "git push*"}]
    assert body["network_mode"] == "full" and body["instructions"] == "be brief"
    unlinked = await client.patch(f"/projects/{project['id']}", json={"repo": ""})
    assert unlinked.json()["repo"] is None
