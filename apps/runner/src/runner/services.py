"""The services tools reach through `ToolContext`, backed by Postgres and disk."""

from __future__ import annotations

import asyncio
import base64
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from harness.tools import AttachmentData
from rag import RagConfig, RagPipeline, RagScope, SearchHit
from schemas import EventType, SessionEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from store import Attachment

from runner.config import RunnerSettings


_pipeline: RagPipeline | None = None


def rag_pipeline(settings: RunnerSettings) -> RagPipeline:
    """One process-wide pipeline; the models inside load on first use."""
    global _pipeline
    if _pipeline is None:
        _pipeline = _build_pipeline(settings)
    return _pipeline


def _build_pipeline(settings: RunnerSettings) -> RagPipeline:
    return RagPipeline(
        RagConfig(
            embedding_model=settings.rag_embedding_model,
            embedding_dim=settings.rag_embedding_dim,
            reranker_model=settings.rag_reranker_model,
            chunk_tokens=settings.rag_chunk_tokens,
            chunk_overlap=settings.rag_chunk_overlap,
            candidate_k=settings.rag_candidate_k,
            top_k=settings.rag_top_k,
        )
    )


@dataclass
class ProjectKnowledge:
    """knowledge_search over one user's one project."""

    factory: async_sessionmaker[AsyncSession]
    pipeline: RagPipeline
    scope: RagScope

    async def search(self, query: str, top_k: int) -> list[SearchHit]:
        async with self.factory() as db:
            return await self.pipeline.search(db, query, scope=self.scope, top_k=top_k)


@dataclass
class SessionAttachments:
    """Attachments of one session (never another user's or project's)."""

    factory: async_sessionmaker[AsyncSession]
    user_id: uuid.UUID
    project_id: uuid.UUID
    session_id: uuid.UUID
    _inline: dict[str, str] = field(default_factory=dict)

    async def load(self, attachment_id: str) -> AttachmentData | None:
        try:
            att_id = uuid.UUID(attachment_id)
        except ValueError:
            return None
        async with self.factory() as db:
            row = await db.scalar(
                select(Attachment).where(
                    Attachment.id == att_id,
                    Attachment.user_id == self.user_id,
                    Attachment.project_id == self.project_id,
                    Attachment.session_id == self.session_id,
                )
            )
        if row is None:
            return None
        try:
            data = await asyncio.to_thread(Path(row.path).read_bytes)
        except OSError:
            return None
        return AttachmentData(
            id=str(row.id), filename=row.filename, content_type=row.content_type, data=data
        )

    async def inline_images(self, events: list[SessionEvent]) -> dict[str, str]:
        """id → data URI for every image attached in ``events`` (for vision models)."""
        out = self._inline
        for event in events:
            if event.type != EventType.USER_MESSAGE:
                continue
            for att in event.payload.get("attachments") or []:
                if not str(att.get("content_type", "")).startswith("image/"):
                    continue
                if att["id"] in out:
                    continue
                found = await self.load(str(att["id"]))
                if found is not None:
                    encoded = base64.b64encode(found.data).decode()
                    out[found.id] = f"data:{found.content_type};base64,{encoded}"
        return out
