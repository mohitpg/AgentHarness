// Mirrors the apps/api DTOs and the packages/schemas session event contract.

// A project scopes all user data (sessions, uploads, indexed docs). Linked to
// a GitHub repo, its sessions get a sandbox and a branch each.
export type NetworkMode = 'none' | 'allowlist' | 'full'

export interface PermissionRule {
  tool: string
  action: 'allow' | 'ask' | 'deny'
  pattern?: string
}

export interface Project {
  id: string
  name: string
  repo: string | null
  default_branch: string | null
  installation_id: number | null
  instructions: string | null
  setup_script: string | null
  network_mode: NetworkMode
  permission_rules: PermissionRule[]
  created_at: string
  updated_at: string
}

export type ProjectPatch = Partial<
  Pick<Project, 'name' | 'instructions' | 'setup_script' | 'network_mode' | 'permission_rules'>
> & { repo?: string; installation_id?: number | null; default_branch?: string }

export type SessionStatus = 'idle' | 'running' | 'awaiting_input' | 'error'
export type PermissionMode = 'plan' | 'auto' | 'ask'

export interface Session {
  id: string
  title: string | null
  status: SessionStatus
  model: string | null
  permission_mode: PermissionMode
  base_branch: string | null
  work_branch: string | null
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
    | 'tool.started'
    | 'approval.requested'
    | 'approval.resolved'
    | 'input.requested'
    | 'run.started'
    | 'run.finished'
    | 'sandbox.status'
    | 'git.updated'
    | 'git.sync'
    | 'git.pushed'
    | 'pr.opened'
    | 'context.compacted'
    | 'subagent.started'
    | 'hook.result'
    | 'mcp.status'
    | string
  payload: Record<string, unknown>
  created_at: string | null
}

// ── Models, GitHub, diffs ─────────────────────────────────────────
export interface ModelInfo {
  id: string
  name: string
  context_length: number
  prompt_price: number // USD per million tokens
  completion_price: number
  supports_vision: boolean
}

export interface ModelList {
  default: string
  models: ModelInfo[]
}

export interface GitHubInstallation {
  installation_id: number
  account_login: string
  account_type: string
}

export interface GitHubStatus {
  configured: boolean
  installations: GitHubInstallation[]
}

export interface Repo {
  full_name: string
  default_branch: string
  private: boolean
  installation_id: number
  html_url: string | null
}

export interface DiffFile {
  filename: string
  status: string
  additions: number
  deletions: number
  patch: string | null
  previous_filename: string | null
}

export interface SessionDiff {
  base: string | null
  head: string | null
  ahead_by: number
  behind_by: number
  html_url: string | null
  files: DiffFile[]
  note: string | null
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

// ── Project extensions (Settings) ─────────────────────────────────
// Saved headers are write-only: the API returns their names, never values.
export interface McpServer {
  id: string
  name: string
  url: string
  header_names: string[]
  tool_allowlist: string[]
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface McpServerInput {
  name?: string
  url?: string
  // Replaces every saved header; {} removes them; omitted keeps them.
  headers?: Record<string, string>
  tool_allowlist?: string[]
  enabled?: boolean
}

export interface A2AAgent {
  id: string
  name: string
  url: string
  description: string
  header_names: string[]
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface A2AAgentInput {
  name?: string
  url?: string
  description?: string
  headers?: Record<string, string>
  enabled?: boolean
}

export type DefinitionKind = 'agent' | 'skill'

export interface Definition {
  id: string
  kind: DefinitionKind
  name: string
  description: string
  body: string
  tools: string[] | null
  model: string | null
  max_turns: number | null
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface DefinitionInput {
  kind?: DefinitionKind
  name?: string
  description?: string
  body?: string
  tools?: string[] | null
  model?: string | null
  max_turns?: number | null
  enabled?: boolean
}

export interface ApiToken {
  id: string
  name: string
  prefix: string
  last_used_at: string | null
  expires_at: string | null
  created_at: string
}

export interface ApiTokenCreated extends ApiToken {
  token: string
}
