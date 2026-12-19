"""
`index_document` runs: read the staged upload, chunk, embed, store.

The API created the `rag_documents` row as `queued` and staged the bytes; this
fills that row (status indexing → ready, or failed) so the Sources panel can
show progress by polling the document list.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from pathlib import Path

from rag import RagScope, UnsupportedDocumentError, VectorStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from store import Lease, Run
from store.queue import finish, retry_later

from runner.config import RunnerSettings
from runner.services import rag_pipeline

logger = logging.getLogger(__name__)


async def index_document(
    run: Run,
    lease: Lease,
    factory: async_sessionmaker[AsyncSession],
    settings: RunnerSettings,
) -> None:
    p = run.payload
    document_id = uuid.UUID(p["document_id"])
    path = Path(p["path"])
    pipeline = rag_pipeline(settings)
    assert run.user_id is not None and run.project_id is not None
    scope = RagScope(user_id=run.user_id, project_id=run.project_id)

    async with factory() as db:
        await pipeline.store.set_status(db, document_id, "indexing", progress=10)
        await db.commit()
    try:
        data = await asyncio.to_thread(path.read_bytes)
        async with factory() as db:
            result = await pipeline.ingest(
                db,
                scope=scope,
                filename=p.get("filename") or path.name,
                content_type=p.get("content_type"),
                data=data,
                session_id=uuid.UUID(p["session_id"]) if p.get("session_id") else None,
                document_id=document_id,
            )
            # The lease is checked here, at commit, rather than up front: a
            # share lock held through embedding would stall the heartbeat.
            if not await finish(db, lease, "succeeded", result={"num_chunks": result.num_chunks}):
                await db.rollback()
                return  # taken over meanwhile; the new owner indexes it
            await db.commit()
    except (UnsupportedDocumentError, ValueError, FileNotFoundError) as exc:
        # Retrying won't help: the file is gone or can't be read.
        await _fail(factory, lease, document_id, str(exc), retry=False)
    except Exception as exc:
        logger.exception("indexing %s failed", document_id)
        await _fail(factory, lease, document_id, str(exc) or type(exc).__name__, retry=True)
        return  # keep the staged file for the retry
    with contextlib.suppress(OSError):
        path.unlink()


async def _fail(
    factory: async_sessionmaker[AsyncSession],
    lease: Lease,
    document_id: uuid.UUID,
    error: str,
    *,
    retry: bool,
) -> None:
    store = VectorStore()
    async with factory() as db:
        outcome = await retry_later(db, lease, error) if retry else "failed"
        if not retry:
            await finish(db, lease, "failed", error=error)
        if outcome == "queued":
            await store.set_status(db, document_id, "queued", error=error)
        elif outcome == "failed":
            await store.set_status(db, document_id, "failed", error=error)
        await db.commit()
