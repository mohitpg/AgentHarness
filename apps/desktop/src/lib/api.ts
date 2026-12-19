// REST helpers for the backend. Every call goes through `authFetch`, which adds
// the bearer token and the active project (X-Project-Id).

import { authFetch } from './auth'
import type {
  AttachmentRef,
  MessageAccepted,
  Project,
  RagDocument,
  RagSearchResponse,
  Session,
} from '../types'

export const API_BASE: string = window.api?.baseUrl ?? 'http://localhost:8000'

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    // Surface the backend's error detail (e.g. unsupported file, too large).
    const detail = await res.json().catch(() => null)
    throw new Error(
      typeof detail?.detail === 'string' ? detail.detail : `${res.status} ${res.statusText}`,
    )
  }
  return res.json() as Promise<T>
}

async function ok(res: Response): Promise<void> {
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`)
}

function postJson(url: string, body: unknown): Promise<Response> {
  return authFetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

// ── Sessions ──────────────────────────────────────────────────────────
export async function listSessions(): Promise<Session[]> {
  return json(await authFetch(`${API_BASE}/sessions`))
}

export async function deleteSession(id: string): Promise<void> {
  await ok(await authFetch(`${API_BASE}/sessions/${id}`, { method: 'DELETE' }))
}

// Append a user message. The session is created by its first message.
export async function postMessage(
  sessionId: string,
  content: string,
  attachmentIds: string[] = [],
): Promise<MessageAccepted> {
  return json(
    await postJson(`${API_BASE}/sessions/${sessionId}/messages`, {
      content,
      attachment_ids: attachmentIds,
    }),
  )
}

export async function interruptSession(sessionId: string): Promise<void> {
  await ok(await authFetch(`${API_BASE}/sessions/${sessionId}/interrupt`, { method: 'POST' }))
}

// The session's event stream (SSE over fetch, so it carries the auth headers).
// Replays the log after `after`, then stays open for live events.
export function openEventStream(
  sessionId: string,
  after: number,
  signal: AbortSignal,
): Promise<Response> {
  return authFetch(`${API_BASE}/sessions/${sessionId}/events?after=${after}`, {
    headers: { Accept: 'text/event-stream' },
    signal,
  })
}

// ── Attachments ──────────────────────────────────────────────────────
export async function uploadAttachment(
  file: File,
  sessionId?: string | null,
): Promise<AttachmentRef & { byte_size: number }> {
  const form = new FormData()
  form.append('file', file)
  if (sessionId) form.append('session_id', sessionId)
  return json(await authFetch(`${API_BASE}/attachments`, { method: 'POST', body: form }))
}

// An attachment's bytes, fetched with auth (an <img src> can't send the bearer
// token) — used for message thumbnails via an object URL.
export async function fetchAttachment(id: string): Promise<Blob> {
  const res = await authFetch(`${API_BASE}/attachments/${id}`)
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`)
  return res.blob()
}

// ── RAG ─────────────────────────────────────────────────────────────
// Queues the document for indexing; poll listDocuments() for its status.
export async function uploadDocument(file: File, sessionId?: string | null): Promise<RagDocument> {
  const form = new FormData()
  form.append('file', file)
  if (sessionId) form.append('session_id', sessionId)
  return json(await authFetch(`${API_BASE}/rag/documents`, { method: 'POST', body: form }))
}

export async function listDocuments(): Promise<RagDocument[]> {
  return json(await authFetch(`${API_BASE}/rag/documents`))
}

export async function deleteDocument(id: string): Promise<void> {
  await ok(await authFetch(`${API_BASE}/rag/documents/${id}`, { method: 'DELETE' }))
}

export async function searchRag(query: string, topK?: number): Promise<RagSearchResponse> {
  return json(await postJson(`${API_BASE}/rag/search`, { query, top_k: topK ?? null }))
}

// ── Projects ──────────────────────────────────────────────────────────
export async function listProjects(): Promise<Project[]> {
  return json(await authFetch(`${API_BASE}/projects`))
}

export async function createProject(name: string): Promise<Project> {
  return json(await postJson(`${API_BASE}/projects`, { name }))
}

export async function deleteProject(id: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/projects/${id}`, { method: 'DELETE' })
  if (!res.ok) {
    const detail = await res.json().catch(() => null)
    throw new Error(detail?.detail ?? `${res.status} ${res.statusText}`)
  }
}
