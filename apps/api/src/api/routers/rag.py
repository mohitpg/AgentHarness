"""
/rag — document ingestion + hybrid retrieval.

  POST   /rag/documents          stage the upload, queue an index_document run (202)
  GET    /rag/documents          list documents with their indexing status
  DELETE /rag/documents/{id}     delete a document and its chunks
  POST   /rag/search             hybrid search (HNSW vector + full-text/BM25)
                                 → cross-encoder rerank → top-k chunks

Indexing runs on the runner: the upload creates a `queued` document row and an
`index_document` run, and the runner moves the row through indexing → ready (or
failed). The Sources panel polls the list while anything is in flight. Search
runs here, in-process; its models load lazily on first use.

Every endpoint is scoped to the caller's user + active project (`X-Project-Id`):
documents are stored with that owner, and list/delete/search only ever see it.
"""

from __future__ import annotations

import logging
import uuid
from functools import lru_cache

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
    status,
)
from rag import RagConfig, RagPipeline, RagScope
from sqlalchemy.ext.asyncio import AsyncSession
from store.queue import enqueue

from api.config import get_settings
from api.db.session import get_db
from api.deps import Scope, get_scope, scoped_session_id
from api.schemas.rag import (
    RagDocumentRead,
    RagSearchHit,
    RagSearchRequest,
    RagSearchResponse,
)
from api.services.staging import check_size, safe_name, staging_dir

logger = logging.getLogger(__name__)
router = APIRouter()


def _rag_scope(scope: Scope) -> RagScope:
    return RagScope(user_id=scope.user_id, project_id=scope.project_id)


@lru_cache
def _pipeline() -> RagPipeline:
    """One process-wide pipeline; underlying models are cached in packages/rag."""
    s = get_settings()
    return RagPipeline(
        RagConfig(
            embedding_model=s.rag_embedding_model,
            embedding_dim=s.rag_embedding_dim,
            reranker_model=s.rag_reranker_model,
            chunk_tokens=s.rag_chunk_tokens,
            chunk_overlap=s.rag_chunk_overlap,
            candidate_k=s.rag_candidate_k,
            top_k=s.rag_top_k,
        )
    )


def get_pipeline() -> RagPipeline:
    return _pipeline()


@router.post(
    "/documents", response_model=RagDocumentRead, status_code=status.HTTP_202_ACCEPTED
)
async def upload_document(
    file: UploadFile = File(...),
    session_id: uuid.UUID | None = Form(default=None),
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    pipeline: RagPipeline = Depends(get_pipeline),
) -> RagDocumentRead:
    """Stage the file and queue it for indexing; poll the list for progress."""
    settings = get_settings()
    data = await file.read()
    check_size(data, settings.rag_max_upload_bytes)
    session_id = await scoped_session_id(db, scope, session_id)
    filename = file.filename or "document"

    document_id = await pipeline.store.create_pending(
        db,
        scope=_rag_scope(scope),
        filename=filename,
        content_type=file.content_type,
        session_id=session_id,
        byte_size=len(data),
    )
    path = staging_dir(settings.rag_upload_dir, "agentharness_uploads") / (
        f"{document_id}__{safe_name(filename, 'document')}"
    )
    path.write_bytes(data)
    await enqueue(
        db,
        "index_document",
        user_id=scope.user_id,
        project_id=scope.project_id,
        payload={
            "document_id": str(document_id),
            "path": str(path),
            "filename": filename,
            "content_type": file.content_type,
            "session_id": str(session_id) if session_id else None,
        },
    )
    await db.commit()
    rows = await pipeline.store.list_documents(db, _rag_scope(scope))
    row = next(r for r in rows if r["id"] == document_id)
    return RagDocumentRead(**row)


@router.get("/documents", response_model=list[RagDocumentRead])
async def list_documents(
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    pipeline: RagPipeline = Depends(get_pipeline),
) -> list[RagDocumentRead]:
    rows = await pipeline.store.list_documents(db, _rag_scope(scope))
    return [RagDocumentRead(**row) for row in rows]


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    pipeline: RagPipeline = Depends(get_pipeline),
) -> None:
    deleted = await pipeline.store.delete_document(db, document_id, _rag_scope(scope))
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")


@router.post("/search", response_model=RagSearchResponse)
async def search(
    payload: RagSearchRequest,
    scope: Scope = Depends(get_scope),
    db: AsyncSession = Depends(get_db),
    pipeline: RagPipeline = Depends(get_pipeline),
) -> RagSearchResponse:
    hits = await pipeline.search(
        db,
        payload.query,
        scope=_rag_scope(scope),
        top_k=payload.top_k,
        candidate_k=payload.candidate_k,
    )
    return RagSearchResponse(
        query=payload.query,
        hits=[
            RagSearchHit(
                chunk_id=h.chunk_id,
                document_id=h.document_id,
                filename=h.filename,
                chunk_index=h.chunk_index,
                content=h.content,
                score=h.score,
                sources=h.sources,
            )
            for h in hits
        ],
    )
