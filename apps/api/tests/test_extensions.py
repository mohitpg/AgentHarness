"""Phase 5: MCP servers, external agents, definitions, API tokens and /a2a."""

from __future__ import annotations

import uuid

import pytest
from api.config import get_settings
from api.main import app
from api.models import McpServer, Project, Run, User
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from store import append_event, decrypt_headers

KEY = "test-credentials-key"


@pytest.fixture
async def client(db_factory, bus):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setattr(get_settings(), "credentials_key", KEY)


async def _add_user(db_factory, user) -> uuid.UUID:  # type: ignore[no-untyped-def]
    async with db_factory() as db:
        db.add(User(id=user.id, email=user.email))
        project = Project(owner_id=user.id, name="p")
        db.add(project)
        await db.commit()
        return project.id


@pytest.fixture
async def scope(auth, db_factory):
    user = auth.make_user()
    return auth.as_user(user, await _add_user(db_factory, user))


# ── MCP servers ──────────────────────────────────────────────────────────────


async def test_mcp_server_headers_are_encrypted_and_never_returned(
    client, scope, db_factory, credentials
):
    resp = await client.post("/mcp-servers", json={
        "name": "linear",
        "url": "https://mcp.linear.app/mcp",
        "headers": {"Authorization": "Bearer s3cret"},
        "tool_allowlist": ["search_issues"],
    })
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["header_names"] == ["Authorization"] and "s3cret" not in resp.text
    assert body["tool_allowlist"] == ["search_issues"] and body["enabled"] is True

    async with db_factory() as db:
        row = await db.get(McpServer, uuid.UUID(body["id"]))
        assert "s3cret" not in row.headers_encrypted
        assert decrypt_headers(KEY, row.headers_encrypted) == {"Authorization": "Bearer s3cret"}

    listed = (await client.get("/mcp-servers")).json()
    assert [s["name"] for s in listed] == ["linear"] and "s3cret" not in str(listed)

    # Patching other fields keeps the headers; sending {} clears them.
    resp = await client.patch(f"/mcp-servers/{body['id']}", json={"enabled": False})
    assert resp.json()["header_names"] == ["Authorization"]
    resp = await client.patch(f"/mcp-servers/{body['id']}", json={"headers": {}})
    assert resp.json()["header_names"] == []

    assert (await client.delete(f"/mcp-servers/{body['id']}")).status_code == 204
    assert (await client.get("/mcp-servers")).json() == []


async def test_mcp_server_validation_and_conflicts(client, scope, credentials):
    ok = {"name": "linear", "url": "https://mcp.linear.app/mcp"}
    assert (await client.post("/mcp-servers", json=ok)).status_code == 201
    assert (await client.post("/mcp-servers", json=ok)).status_code == 409
    for bad in (
        {"name": "Has_Underscore", "url": "https://x.example"},
        {"name": "ok", "url": "ftp://x.example"},
        {"name": "ok", "url": "https://x.example", "headers": {"Bad Header": "v"}},
    ):
        assert (await client.post("/mcp-servers", json=bad)).status_code == 422, bad


async def test_headers_need_a_credentials_key(client, scope, monkeypatch):
    monkeypatch.setattr(get_settings(), "credentials_key", "")
    resp = await client.post("/mcp-servers", json={
        "name": "a", "url": "https://x.example/mcp", "headers": {"X-Api-Key": "k"},
    })
    assert resp.status_code == 503 and "CREDENTIALS_KEY" in resp.json()["detail"]
    # Without headers there is nothing to encrypt.
    resp = await client.post("/a2a-agents", json={"name": "b", "url": "https://x.example/a2a"})
    assert resp.status_code == 201


async def test_another_users_rows_are_not_visible(client, auth, db_factory, credentials):
    alice = auth.make_user()
    auth.as_user(alice, await _add_user(db_factory, alice))
    created = (await client.post("/a2a-agents", json={
        "name": "billing", "url": "https://agents.example.com/a2a", "description": "Billing",
    })).json()

    bob = auth.make_user()
    auth.as_user(bob, await _add_user(db_factory, bob))
    assert (await client.get("/a2a-agents")).json() == []
    resp = await client.patch(f"/a2a-agents/{created['id']}", json={"enabled": False})
    assert resp.status_code == 404
    assert (await client.delete(f"/a2a-agents/{created['id']}")).status_code == 404


# ── Definitions ──────────────────────────────────────────────────────────────


async def test_definitions_keep_agent_settings_and_ignore_them_for_skills(client, scope):
    agent = (await client.post("/definitions", json={
        "kind": "agent", "name": "planner", "description": "Plans work",
        "body": "  You plan.  ", "tools": ["read", "grep"], "max_turns": 10,
    })).json()
    assert agent["body"] == "You plan." and agent["tools"] == ["read", "grep"]
    assert agent["max_turns"] == 10 and agent["model"] is None

    skill = (await client.post("/definitions", json={
        "kind": "skill", "name": "notes", "description": "Release notes",
        "body": "Group by area.", "tools": ["read"],
    })).json()
    assert skill["tools"] is None

    assert [d["name"] for d in (await client.get("/definitions?kind=agent")).json()] == [
        "planner"
    ]
    assert len((await client.get("/definitions")).json()) == 2

    patched = (await client.patch(f"/definitions/{agent['id']}", json={
        "model": "anthropic/claude-sonnet-4", "tools": None,
    })).json()
    assert patched["model"] == "anthropic/claude-sonnet-4" and patched["tools"] is None
    assert patched["max_turns"] == 10

    blank = await client.post("/definitions", json={
        "kind": "skill", "name": "x", "description": "d", "body": "   ",
    })
    assert blank.status_code == 422


# ── API tokens and /a2a ──────────────────────────────────────────────────────


async def _token(client) -> str:  # type: ignore[no-untyped-def]
    resp = await client.post("/api-tokens", json={"name": "ci", "expires_in_days": 30})
    assert resp.status_code == 201
    return resp.json()["token"]


async def _rpc(  # type: ignore[no-untyped-def]
    client, token: str, method: str, params: dict | None = None
):
    resp = await client.post(
        "/a2a",
        json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == 7
    return body


def _message(text: str, **extra: str) -> dict:
    return {"message": {"kind": "message", "role": "user", "messageId": uuid.uuid4().hex,
                        "parts": [{"kind": "text", "text": text}], **extra}}


async def test_api_tokens_are_shown_once_and_can_be_revoked(client, scope):
    token = await _token(client)
    assert token.startswith("ahp_")
    [listed] = (await client.get("/api-tokens")).json()
    assert "token" not in listed and token.startswith(listed["prefix"])
    assert listed["expires_at"] is not None

    assert (await client.delete(f"/api-tokens/{listed['id']}")).status_code == 204
    assert (await client.get("/api-tokens")).json() == []
    resp = await client.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": "tasks/get"},
                             headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


async def test_agent_card_is_public(client):
    card = (await client.get("/a2a/.well-known/agent-card.json")).json()
    assert card["url"] == "http://t/a2a" and card["capabilities"]["streaming"] is False
    assert card["securitySchemes"]["bearer"]["scheme"] == "bearer"
    assert (await client.get("/.well-known/agent-card.json")).json() == card


async def test_a2a_needs_a_personal_token(client):
    for headers in ({}, {"Authorization": "Bearer not-a-token"},
                    {"Authorization": "Bearer ahp_unknown"}):
        resp = await client.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": "x"},
                                 headers=headers)
        assert resp.status_code == 401


async def test_a2a_message_starts_a_session_and_the_task_follows_the_run(
    client, scope, db_factory
):
    token = await _token(client)
    first = (await _rpc(client, token, "message/send", _message("Summarise our docs")))["result"]
    assert first["kind"] == "task" and first["status"]["state"] == "submitted"
    sid, task_id = uuid.UUID(first["contextId"]), uuid.UUID(first["id"])

    session = (await client.get(f"/sessions/{sid}")).json()
    assert session["title"] == "Summarise our docs" and session["status"] == "running"

    # Another message in the same context steers the same run.
    again = (await _rpc(client, token, "message/send",
                        _message("only the README", contextId=str(sid))))["result"]
    assert again["id"] == str(task_id)

    # The run finishes with an answer.
    async with db_factory() as db:
        run = await db.get(Run, task_id)
        run.status = "succeeded"
        await append_event(db, sid, "assistant.message",
                           {"content": "Working…", "tool_calls": [{"id": "c1"}]}, run_id=task_id)
        await append_event(db, sid, "assistant.message",
                           {"content": "Here is the summary.", "tool_calls": []}, run_id=task_id)
        await db.commit()

    done = (await _rpc(client, token, "tasks/get", {"id": str(task_id)}))["result"]
    assert done["status"]["state"] == "completed"
    assert done["artifacts"][0]["parts"] == [{"kind": "text", "text": "Here is the summary."}]


async def test_a2a_input_required_carries_the_question(client, scope, db_factory):
    token = await _token(client)
    task = (await _rpc(client, token, "message/send", _message("Book a room")))["result"]
    sid, task_id = uuid.UUID(task["contextId"]), uuid.UUID(task["id"])
    async with db_factory() as db:
        (await db.get(Run, task_id)).status = "awaiting_input"
        await append_event(db, sid, "input.requested",
                           {"call_id": "q1", "question": "Which floor?"}, run_id=task_id)
        await db.commit()
    got = (await _rpc(client, token, "tasks/get", {"id": str(task_id)}))["result"]
    assert got["status"]["state"] == "input-required"
    assert got["status"]["message"]["parts"][0]["text"] == "Which floor?"


async def test_a2a_cancel_and_errors(client, scope, auth, db_factory):
    token = await _token(client)
    task = (await _rpc(client, token, "message/send", _message("Long job")))["result"]
    cancelled = (await _rpc(client, token, "tasks/cancel", {"id": task["id"]}))["result"]
    assert cancelled["status"]["state"] == "canceled"
    again = await _rpc(client, token, "tasks/cancel", {"id": task["id"]})
    assert again["error"]["code"] == -32002

    assert (await _rpc(client, token, "tasks/get", {"id": str(uuid.uuid4())}))["error"][
        "code"] == -32001
    assert (await _rpc(client, token, "nope/nope"))["error"]["code"] == -32601
    assert (await _rpc(client, token, "message/stream", _message("x")))["error"][
        "code"] == -32004
    assert (await _rpc(client, token, "message/send", {"message": {"parts": []}}))["error"][
        "code"] == -32602

    # Another user's session can't be continued with its context id.
    other = auth.make_user()
    other_scope = auth.as_user(other, await _add_user(db_factory, other))
    theirs = (await client.post(f"/sessions/{uuid.uuid4()}/messages",
                                json={"content": "private"})).json()
    async with db_factory() as db:
        their_run = await db.get(Run, uuid.UUID(theirs["run_id"]))
        assert their_run.user_id == other_scope.user_id
        their_sid = str(their_run.session_id)
    hijack = await _rpc(client, token, "message/send", _message("hi", contextId=their_sid))
    assert "error" in hijack
    assert (await _rpc(client, token, "tasks/get", {"id": theirs["run_id"]}))["error"][
        "code"] == -32001
    async with db_factory() as db:
        runs = list((await db.execute(select(Run))).scalars())
    assert all(r.session_id is not None for r in runs)
