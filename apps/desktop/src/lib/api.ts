// REST helpers for the backend. Every call goes through `authFetch`, which adds
// the bearer token and the active project (X-Project-Id).

import { authFetch } from './auth'
import type {
  A2AAgent,
  A2AAgentInput,
  ApiToken,
  ApiTokenCreated,
  AttachmentRef,
  Definition,
  DefinitionInput,
  DefinitionKind,
  GitHubStatus,
  McpServer,
  McpServerInput,
  MessageAccepted,
  ModelList,
  PermissionMode,
  Project,
  ProjectPatch,
  RagDocument,
  RagSearchResponse,
  Repo,
  Session,
  SessionDiff,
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

function patchJson(url: string, body: unknown): Promise<Response> {
  return authFetch(url, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

// ── Sessions ──────────────────────────────────────────────────────────
export async function listSessions(): Promise<Session[]> {
  return json(await authFetch(`${API_BASE}/sessions`))
}

export async function getSession(id: string): Promise<Session> {
  return json(await authFetch(`${API_BASE}/sessions/${id}`))
}

export interface SessionPatch {
  title?: string
  model?: string
  permission_mode?: PermissionMode
}

export async function updateSession(id: string, patch: SessionPatch): Promise<Session> {
  return json(await patchJson(`${API_BASE}/sessions/${id}`, patch))
}

export async function deleteSession(id: string): Promise<void> {
  await ok(await authFetch(`${API_BASE}/sessions/${id}`, { method: 'DELETE' }))
}

// Settings a draft session is created with (by its first message).
export interface DraftSettings {
  model?: string | null
  permission_mode?: PermissionMode
}

// Append a user message. The session is created by its first message.
export async function postMessage(
  sessionId: string,
  content: string,
  attachmentIds: string[] = [],
  draft: DraftSettings = {},
): Promise<MessageAccepted> {
  return json(
    await postJson(`${API_BASE}/sessions/${sessionId}/messages`, {
      content,
      attachment_ids: attachmentIds,
      model: draft.model ?? null,
      permission_mode: draft.permission_mode ?? null,
    }),
  )
}

// Allow or deny a tool call the agent is waiting on.
export async function answerApproval(
  sessionId: string,
  callId: string,
  decision: 'allow' | 'deny',
  remember = false,
): Promise<void> {
  await json(
    await postJson(`${API_BASE}/sessions/${sessionId}/approvals/${encodeURIComponent(callId)}`, {
      decision,
      remember,
    }),
  )
}

// Tell the agent the user pushed commits to the session branch.
export async function notifyGitPush(sessionId: string, sha: string | null): Promise<void> {
  await json(await postJson(`${API_BASE}/sessions/${sessionId}/git/notify`, { sha }))
}

export async function getSessionDiff(sessionId: string): Promise<SessionDiff> {
  return json(await authFetch(`${API_BASE}/sessions/${sessionId}/diff`))
}

// ── Models ────────────────────────────────────────────────────────────
export async function listModels(): Promise<ModelList> {
  return json(await authFetch(`${API_BASE}/models`))
}

// ── GitHub ────────────────────────────────────────────────────────────
export async function githubStatus(): Promise<GitHubStatus> {
  return json(await authFetch(`${API_BASE}/github/status`))
}

// A URL to open in the browser: install the App or change its repo access.
export async function githubConnectUrl(): Promise<string> {
  return (await json<{ url: string }>(await postJson(`${API_BASE}/github/connect`, {}))).url
}

export async function listRepos(): Promise<Repo[]> {
  return json(await authFetch(`${API_BASE}/github/repos`))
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

export async function updateProject(id: string, patch: ProjectPatch): Promise<Project> {
  return json(await patchJson(`${API_BASE}/projects/${id}`, patch))
}

export async function deleteProject(id: string): Promise<void> {
  const res = await authFetch(`${API_BASE}/projects/${id}`, { method: 'DELETE' })
  if (!res.ok) {
    const detail = await res.json().catch(() => null)
    throw new Error(detail?.detail ?? `${res.status} ${res.statusText}`)
  }
}

// ── Project extensions (Settings) ─────────────────────────────────────
// All scoped to the active project (X-Project-Id).
async function remove(url: string): Promise<void> {
  const res = await authFetch(url, { method: 'DELETE' })
  if (!res.ok) await json(res)
}

export async function listMcpServers(): Promise<McpServer[]> {
  return json(await authFetch(`${API_BASE}/mcp-servers`))
}

export async function createMcpServer(input: McpServerInput): Promise<McpServer> {
  return json(await postJson(`${API_BASE}/mcp-servers`, input))
}

export async function updateMcpServer(id: string, input: McpServerInput): Promise<McpServer> {
  return json(await patchJson(`${API_BASE}/mcp-servers/${id}`, input))
}

export async function deleteMcpServer(id: string): Promise<void> {
  await remove(`${API_BASE}/mcp-servers/${id}`)
}

export async function listA2AAgents(): Promise<A2AAgent[]> {
  return json(await authFetch(`${API_BASE}/a2a-agents`))
}

export async function createA2AAgent(input: A2AAgentInput): Promise<A2AAgent> {
  return json(await postJson(`${API_BASE}/a2a-agents`, input))
}

export async function updateA2AAgent(id: string, input: A2AAgentInput): Promise<A2AAgent> {
  return json(await patchJson(`${API_BASE}/a2a-agents/${id}`, input))
}

export async function deleteA2AAgent(id: string): Promise<void> {
  await remove(`${API_BASE}/a2a-agents/${id}`)
}

export async function listDefinitions(kind: DefinitionKind): Promise<Definition[]> {
  return json(await authFetch(`${API_BASE}/definitions?kind=${kind}`))
}

export async function createDefinition(input: DefinitionInput): Promise<Definition> {
  return json(await postJson(`${API_BASE}/definitions`, input))
}

export async function updateDefinition(id: string, input: DefinitionInput): Promise<Definition> {
  return json(await patchJson(`${API_BASE}/definitions/${id}`, input))
}

export async function deleteDefinition(id: string): Promise<void> {
  await remove(`${API_BASE}/definitions/${id}`)
}

export async function listApiTokens(): Promise<ApiToken[]> {
  return json(await authFetch(`${API_BASE}/api-tokens`))
}

export async function createApiToken(
  name: string,
  expiresInDays: number | null,
): Promise<ApiTokenCreated> {
  return json(await postJson(`${API_BASE}/api-tokens`, { name, expires_in_days: expiresInDays }))
}

export async function revokeApiToken(id: string): Promise<void> {
  await remove(`${API_BASE}/api-tokens/${id}`)
}
