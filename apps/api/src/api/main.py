""" FastAPI application entry point. """

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: E402
from telemetry import setup_telemetry  # noqa: E402

from api.config import get_settings  # noqa: E402
from api.db.redis import redis_client  # noqa: E402
from api.db.session import engine  # noqa: E402
from api.routers import (  # noqa: E402
    a2a,
    api_tokens,
    attachments,
    auth,
    extensions,
    github,
    gitproxy,
    health,
    models,
    projects,
    rag,
    sessions,
)

settings = get_settings()
logger = logging.getLogger(__name__)

# Not traced as HTTP requests: probes, the long-lived event streams, and git
# traffic from sandboxes.
_UNTRACED_URLS = "/health,/sessions/[^/]+/events,/git/"


def _warn_on_insecure_config() -> None:
    if settings.secret_key == "CHANGE_ME_IN_PRODUCTION":
        logger.warning("SECRET_KEY is the default; anyone can forge access tokens. Set it in .env.")
    if not (settings.google_client_id and settings.google_client_secret):
        logger.warning("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET unset; nobody can sign in.")


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    setup_telemetry("agentharness-api")
    _warn_on_insecure_config()
    yield
    await redis_client.aclose()
    await engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    debug=settings.debug,
    lifespan=lifespan,
    docs_url="/docs" if settings.debug else None,
    redoc_url="/redoc" if settings.debug else None,
)

# CORS – any origin in debug, otherwise only CORS_ORIGINS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.debug else settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Server spans + HTTP metrics
FastAPIInstrumentor.instrument_app(
    app, excluded_urls=_UNTRACED_URLS, exclude_spans=["receive", "send"]
)

app.include_router(health.router, prefix="/health", tags=["health"])
app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(projects.router, prefix="/projects", tags=["projects"])
app.include_router(sessions.router, prefix="/sessions", tags=["sessions"])
app.include_router(attachments.router, prefix="/attachments", tags=["attachments"])
app.include_router(rag.router, prefix="/rag", tags=["rag"])
app.include_router(models.router, prefix="/models", tags=["models"])
app.include_router(github.router, prefix="/github", tags=["github"])
app.include_router(extensions.mcp_router, prefix="/mcp-servers", tags=["extensions"])
app.include_router(extensions.a2a_agents_router, prefix="/a2a-agents", tags=["extensions"])
app.include_router(extensions.definitions_router, prefix="/definitions", tags=["extensions"])
app.include_router(api_tokens.router, prefix="/api-tokens", tags=["extensions"])
# Called by external A2A clients with a personal API token.
app.include_router(a2a.router, prefix="/a2a", tags=["a2a"])
app.include_router(a2a.well_known_router, tags=["a2a"])
# Called by sandboxes with a session-scoped token, not by the desktop.
app.include_router(gitproxy.router, prefix="/git", tags=["git"], include_in_schema=False)
