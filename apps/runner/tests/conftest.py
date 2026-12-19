"""
Fixtures for tests that need a real Postgres (the queue's locking can't be
faked). They use DATABASE_URL with migrations applied (`make migrate`; CI runs
them before the tests) and skip when no database is reachable.

Each test creates its own user and deletes it afterwards; everything else
cascades from that row.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from store import AgentSession, Project, User, make_engine, make_session_factory
from store.config import get_store_settings

if sys.platform == "win32":
    import asyncio

    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture
async def pg() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = make_engine(get_store_settings().database_url, pool_size=5)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1 FROM runs LIMIT 1"))
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"needs a migrated Postgres at DATABASE_URL ({type(exc).__name__})")
    yield make_session_factory(engine)
    await engine.dispose()


@dataclass
class Tenant:
    user_id: uuid.UUID
    project_id: uuid.UUID

    async def new_session(self, factory: async_sessionmaker[AsyncSession]) -> uuid.UUID:
        async with factory() as db:
            s = AgentSession(user_id=self.user_id, project_id=self.project_id, title="t")
            db.add(s)
            await db.commit()
            return s.id


@pytest.fixture
async def tenant(pg: async_sessionmaker[AsyncSession]) -> AsyncIterator[Tenant]:
    uid = uuid.uuid4()
    async with pg() as db:
        db.add(User(id=uid, email=f"{uid.hex}@test.local"))
        await db.flush()
        project = Project(owner_id=uid, name="p")
        db.add(project)
        await db.commit()
        pid = project.id
    yield Tenant(uid, pid)
    async with pg() as db:
        await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": uid})
        await db.commit()
