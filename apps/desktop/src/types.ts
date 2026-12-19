// Mirrors the apps/api DTOs and the packages/schemas session event contract.

// A project scopes all user data (sessions, uploads, indexed docs).
export interface Project {
  id: string
  name: string
  created_at: string
  updated_at: string
}

export type SessionStatus = 'idle' | 'running' | 'awaiting_input' | 'error'

export interface Session {
  id: string
  title: string | null
  status: SessionStatus
  model: string | null
  permission_mode: string
  last_seq: number
  input_tokens: number
  output_tokens: number
  cost_usd: string
  created_at: string
  updated_at: string
}

export interface MessageAccepted {
  seq: number
  run_id: string | null
}

export interface AttachmentRef {
  id: string
  filename: string
  content_type: string
}

export interface ToolCallPayload {
  id: string
  name: string
  arguments: string
}

export interface TodoItem {
  content: string
  status: 'pending' | 'in_progress' | 'completed'
}

// One entry of a session's log (`seq` is null for live-only deltas).
export interface SessionEvent {
  session_id: string
  seq: number | null
  run_id: string | null
  agent_id: string
  type:
    | 'user.message'
    | 'assistant.delta'
    | 'assistant.message'
    | 'tool.result'
    | 'todo.updated'
    | 'run.started'
    | 'run.finished'
    | 'context.compacted'
    | string
  payload: Record<string, unknown>
  created_at: string | null
}

// ── RAG ───────────────────────────────────────────────────────────
export type DocumentStatus = 'queued' | 'indexing' | 'ready' | 'failed'

export interface RagDocument {
  id: string
  filename: string
  content_type: string | null
  source: string
  session_id: string | null
  status: DocumentStatus
  progress: number
  error: string | null
  num_chunks: number
  byte_size: number | null
  created_at: string
}

export interface RagSearchHit {
  chunk_id: string
  document_id: string
  filename: string
  chunk_index: number
  content: string
  score: number
  sources: string[]
}

export interface RagSearchResponse {
  query: string
  hits: RagSearchHit[]
}
