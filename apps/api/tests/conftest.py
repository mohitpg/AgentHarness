"""
Shared pytest fixtures for the API test suite.

The `client` fixture creates an ASGI test client that exercises the full
FastAPI app without spinning up a real server.  DB/Redis checks in the health
endpoint are allowed to fail (returns "degraded") when the services aren't
available in the test environment.

The `auth` fixture stands in for authentication by overriding the auth
dependencies, so router tests don't need a users/projects table or real tokens:

    user = auth.make_user(admin=False)
    auth.as_user(user, project_id)  # a signed-in user acting in a project
"""

from __future__ import annotations

import uuid

import pytest
from api.deps import Principal, Scope, get_principal, get_scope
from api.main import app
from api.models import User
from httpx import ASGITransport, AsyncClient


@pytest.fixture
async def client() -> AsyncClient:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as c:
        yield c


def make_user(*, admin: bool = False, email: str | None = None) -> User:
    uid = uuid.uuid4()
    return User(
        id=uid,
        email=email or f"{uid.hex[:8]}@example.com",
        is_active=True,
        is_superuser=admin,
    )


class AuthOverrides:
    make_user = staticmethod(make_user)

    def as_user(self, user: User, project_id: uuid.UUID | None = None) -> Scope:
        scope = Scope(user_id=user.id, project_id=project_id or uuid.uuid4())
        app.dependency_overrides[get_principal] = lambda: Principal(user=user)
        app.dependency_overrides[get_scope] = lambda: scope
        return scope

    def clear(self) -> None:
        app.dependency_overrides.pop(get_principal, None)
        app.dependency_overrides.pop(get_scope, None)


@pytest.fixture
def auth():
    overrides = AuthOverrides()
    yield overrides
    overrides.clear()


@pytest.fixture
async def db_factory(monkeypatch):
    """In-memory SQLite with every ORM table, wired in as the app's database."""
    from api.db.session import get_db
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import StaticPool
    from store import Base

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr("api.routers.sessions.AsyncSessionLocal", factory)
    yield factory
    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


@pytest.fixture
def bus():
    """Capture what the routers publish instead of talking to Redis."""
    from api.routers.sessions import get_bus
    from store import NullBus

    fake = NullBus()
    app.dependency_overrides[get_bus] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_bus, None)
