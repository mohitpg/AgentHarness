// Folds a session's event stream into what the UI shows: the chat timeline,
// the task list and a per-run trace. One reducer replaces the old useChat,
// useTasks and trace.ts. Events are replayed from seq 0 on open and tailed
// live after that; anything at or below `lastSeq` is a duplicate and ignored.
// A subagent's events (agent_id "task:<callId>") nest under the main agent's
// `task` tool card with that call id.

import type { AttachmentRef, SessionEvent, TodoItem, ToolCallPayload } from '../types'

// 'awaiting': the agent asked for approval and is waiting for the user.
export type ToolStatus = 'running' | 'awaiting' | 'done' | 'error'
export type RunStatus = 'running' | 'succeeded' | 'failed' | 'cancelled' | 'awaiting_input'

export interface ToolItem {
  callId: string
  name: string
  arguments: string
  status: ToolStatus
  output?: string
  // task calls: the subagent's name and the tool calls it made.
  agent?: string
  steps?: ToolItem[]
}

export interface UserItem {
  kind: 'user'
  key: string
  content: string
  attachments: AttachmentRef[]
}

export interface AssistantItem {
  kind: 'assistant'
  key: string
  runId: string | null
  content: string
  reasoning: string
  // True while tokens are still arriving (live deltas, not yet the final message).
  streaming: boolean
  tools: ToolItem[]
}

// A note in the timeline when a run ends other than by simply answering.
export interface RunNoteItem {
  kind: 'run'
  key: string
  runId: string | null
  status: RunStatus
  reason?: string
  error?: string
}

// A git event worth showing in the timeline (merged your commits, a conflict
// the agent must resolve, a push that failed).
export interface GitNoteItem {
  kind: 'git'
  key: string
  status: string
  text: string
}

export type TimelineItem = UserItem | AssistantItem | RunNoteItem | GitNoteItem

export interface PendingApproval {
  callId: string
  name: string
  arguments: string
  reason: string
}

export interface PendingQuestion {
  callId: string
  question: string
  options: string[]
}

export interface GitState {
  branch: string
  sha: string
  commits: number
  at: string | null
}

export interface PullRequest {
  url: string
  number: number
  title: string
}

export interface SandboxState {
  status: string
  detail?: string
}

export interface RunTrace {
  runId: string
  status: RunStatus
  attempt: number
  turns: number
  tools: ToolItem[]
  inputTokens: number
  outputTokens: number
  costUsd: number
  startedAt: string | null
  finishedAt: string | null
  reason?: string
  error?: string
}

export interface SessionView {
  lastSeq: number
  items: TimelineItem[]
  running: boolean
  // The last run parked waiting for an approval or an answer.
  awaiting: boolean
  todos: TodoItem[]
  runs: RunTrace[]
  approvals: PendingApproval[]
  question: PendingQuestion | null
  // The agent's last push of the session branch, and its PR.
  git: GitState | null
  pr: PullRequest | null
  sandbox: SandboxState | null
}

export const emptySession: SessionView = {
  lastSeq: 0,
  items: [],
  running: false,
  awaiting: false,
  todos: [],
  runs: [],
  approvals: [],
  question: null,
  git: null,
  pr: null,
  sandbox: null,
}

function str(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function num(value: unknown): number {
  return typeof value === 'number' ? value : 0
}

function updateRun(
  runs: RunTrace[],
  runId: string | null,
  patch: (run: RunTrace) => RunTrace,
): RunTrace[] {
  if (!runId) return runs
  return runs.map((r) => (r.runId === runId ? patch(r) : r))
}

function updateTool(
  items: TimelineItem[],
  callId: string,
  fn: (tool: ToolItem) => ToolItem,
): TimelineItem[] {
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i]
    if (item.kind !== 'assistant' || !item.tools.some((t) => t.callId === callId)) continue
    const next = items.slice()
    next[i] = { ...item, tools: item.tools.map((t) => (t.callId === callId ? fn(t) : t)) }
    return next
  }
  return items
}

function patchTool(items: TimelineItem[], callId: string, patch: Partial<ToolItem>): TimelineItem[] {
  return updateTool(items, callId, (t) => ({ ...t, ...patch }))
}

const SUBAGENT_PREFIX = 'task:'

// A subagent's event: update the steps of the task card it belongs to.
function applySubagentEvent(state: SessionView, next: SessionView, ev: SessionEvent): SessionView {
  const parent = ev.agent_id.slice(SUBAGENT_PREFIX.length)
  const p = ev.payload
  const patchStep = (callId: string, patch: Partial<ToolItem>): TimelineItem[] =>
    updateTool(next.items, parent, (t) => ({
      ...t,
      steps: (t.steps ?? []).map((s) => (s.callId === callId ? { ...s, ...patch } : s)),
    }))
  switch (ev.type) {
    case 'subagent.started':
      next.items = patchTool(state.items, parent, { agent: str(p.agent) })
      break
    case 'assistant.message': {
      const calls = (p.tool_calls as ToolCallPayload[] | undefined) ?? []
      next.items = updateTool(state.items, parent, (t) => ({
        ...t,
        steps: [
          ...(t.steps ?? []),
          ...calls.map((c) => ({
            callId: c.id,
            name: c.name,
            arguments: c.arguments,
            status: 'running' as const,
          })),
        ],
      }))
      break
    }
    case 'tool.result': {
      const callId = str(p.call_id)
      next.items = patchStep(callId, {
        status: p.is_error === true ? 'error' : 'done',
        output: str(p.output),
      })
      next.approvals = state.approvals.filter((a) => a.callId !== callId)
      break
    }
    case 'approval.requested': {
      const callId = str(p.call_id)
      if (!state.approvals.some((a) => a.callId === callId)) {
        next.approvals = [
          ...state.approvals,
          { callId, name: str(p.name), arguments: str(p.arguments, '{}'), reason: str(p.reason) },
        ]
      }
      next.items = patchStep(callId, { status: 'awaiting' })
      break
    }
    default:
      break
  }
  return next
}

const REASON_TEXT: Record<string, string> = {
  cancelled: 'Stopped.',
  turn_limit: 'Stopped: reached the turn limit for one run.',
  cost_limit: 'Stopped: reached the cost limit for one run.',
  time_limit: 'Stopped: reached the time limit for one run.',
  repeated_calls: 'Stopped: the agent kept repeating the same tool call.',
}

function gitNoteText(p: Record<string, unknown>): string {
  const files = Array.isArray(p.files) ? (p.files as string[]).join(', ') : ''
  switch (p.status) {
    case 'merged':
      return 'Merged your latest commits into the session branch.'
    case 'conflict':
      return `Merging your commits hit conflicts${files ? ` in ${files}` : ''}; the agent is resolving them.`
    default:
      return `Git: ${str(p.detail, 'something went wrong')}`
  }
}

export function runNoteText(note: RunNoteItem): string {
  if (note.status === 'failed') return `Run failed${note.error ? `: ${note.error}` : '.'}`
  return REASON_TEXT[note.reason ?? ''] ?? `Run ${note.status}.`
}

export function applyEvent(state: SessionView, ev: SessionEvent): SessionView {
  if (ev.seq != null && ev.seq <= state.lastSeq) return state
  if (ev.agent_id !== 'main' && ev.type !== 'user.message') {
    if (ev.seq == null) return state
    const advanced = { ...state, lastSeq: ev.seq }
    return ev.agent_id.startsWith(SUBAGENT_PREFIX) ? applySubagentEvent(state, advanced, ev) : advanced
  }
  const next: SessionView = ev.seq != null ? { ...state, lastSeq: ev.seq } : { ...state }
  const p = ev.payload

  switch (ev.type) {
    case 'user.message': {
      next.items = [
        ...state.items,
        {
          kind: 'user',
          key: `u${ev.seq}`,
          content: str(p.content),
          attachments: (p.attachments as AttachmentRef[] | undefined) ?? [],
        },
      ]
      // A run is queued for it, or the active run picks it up. It also
      // answers a pending ask_user question.
      next.running = true
      next.awaiting = false
      next.question = null
      break
    }

    case 'assistant.delta': {
      const items = state.items.slice()
      const last = items[items.length - 1]
      const continuing =
        last !== undefined && last.kind === 'assistant' && last.streaming && last.runId === ev.run_id
      const base: AssistantItem = continuing
        ? (last as AssistantItem)
        : {
            kind: 'assistant',
            key: `d${ev.run_id}:${items.length}`,
            runId: ev.run_id,
            content: '',
            reasoning: '',
            streaming: true,
            tools: [],
          }
      const draft: AssistantItem = {
        ...base,
        content: base.content + str(p.text),
        reasoning: base.reasoning + str(p.reasoning),
      }
      if (continuing) items[items.length - 1] = draft
      else items.push(draft)
      next.items = items
      break
    }

    case 'assistant.message': {
      const calls = (p.tool_calls as ToolCallPayload[] | undefined) ?? []
      const final: AssistantItem = {
        kind: 'assistant',
        key: `a${ev.seq}`,
        runId: ev.run_id,
        content: str(p.content),
        reasoning: str(p.reasoning),
        streaming: false,
        tools: calls.map((c) => ({
          callId: c.id,
          name: c.name,
          arguments: c.arguments,
          status: 'running',
        })),
      }
      const items = state.items.slice()
      const last = items[items.length - 1]
      if (last?.kind === 'assistant' && last.streaming && last.runId === ev.run_id) {
        items[items.length - 1] = final // the final message supersedes the deltas
      } else {
        items.push(final)
      }
      next.items = items
      const usage = (p.usage as Record<string, unknown> | undefined) ?? {}
      next.runs = updateRun(state.runs, ev.run_id, (r) => ({
        ...r,
        turns: r.turns + 1,
        tools: [...r.tools, ...final.tools],
        inputTokens: r.inputTokens + num(usage.input_tokens),
        outputTokens: r.outputTokens + num(usage.output_tokens),
        costUsd: r.costUsd + num(usage.cost_usd),
      }))
      break
    }

    case 'tool.result': {
      const callId = str(p.call_id)
      const patch: Partial<ToolItem> = {
        status: p.is_error === true ? 'error' : 'done',
        output: str(p.output),
      }
      next.items = patchTool(state.items, callId, patch)
      next.runs = state.runs.map((r) => ({
        ...r,
        tools: r.tools.map((t) => (t.callId === callId ? { ...t, ...patch } : t)),
      }))
      next.approvals = state.approvals.filter((a) => a.callId !== callId)
      if (state.question?.callId === callId) next.question = null
      break
    }

    case 'approval.requested': {
      const callId = str(p.call_id)
      if (!state.approvals.some((a) => a.callId === callId)) {
        next.approvals = [
          ...state.approvals,
          { callId, name: str(p.name), arguments: str(p.arguments, '{}'), reason: str(p.reason) },
        ]
      }
      next.items = patchTool(state.items, callId, { status: 'awaiting' })
      break
    }

    case 'approval.resolved': {
      // Written by the API as "main", also for a subagent's call.
      const callId = str(p.call_id)
      next.approvals = state.approvals.filter((a) => a.callId !== callId)
      next.items = patchTool(state.items, callId, { status: 'running' })
      next.items = next.items.map((item) =>
        item.kind === 'assistant' && item.tools.some((t) => t.steps?.some((s) => s.callId === callId))
          ? {
              ...item,
              tools: item.tools.map((t) => ({
                ...t,
                steps: t.steps?.map((s) => (s.callId === callId ? { ...s, status: 'running' as const } : s)),
              })),
            }
          : item,
      )
      break
    }

    case 'hook.result': {
      next.items = [
        ...state.items,
        {
          kind: 'git',
          key: `h${ev.seq}`,
          status: 'error',
          text: `Stop hook \`${str(p.command)}\` failed; the agent is fixing it.`,
        },
      ]
      break
    }

    case 'mcp.status': {
      // Only failures are worth a note; connected servers just add tools.
      const servers = Array.isArray(p.servers) ? (p.servers as Record<string, unknown>[]) : []
      const failed = servers.filter((s) => !s.connected)
      if (failed.length > 0) {
        next.items = [
          ...state.items,
          {
            kind: 'git',
            key: `m${ev.seq}`,
            status: 'error',
            text: failed
              .map((s) => `MCP server ${str(s.name)} is unavailable: ${str(s.error) || 'unknown error'}`)
              .join('\n'),
          },
        ]
      }
      break
    }

    case 'context.compacted': {
      next.items = [
        ...state.items,
        {
          kind: 'git',
          key: `c${ev.seq}`,
          status: 'merged',
          text: 'Earlier conversation was summarised to stay within the model\'s context.',
        },
      ]
      break
    }

    case 'input.requested': {
      next.question = {
        callId: str(p.call_id),
        question: str(p.question),
        options: Array.isArray(p.options) ? (p.options as string[]) : [],
      }
      break
    }

    case 'sandbox.status': {
      next.sandbox = { status: str(p.status), detail: typeof p.detail === 'string' ? p.detail : undefined }
      break
    }

    case 'git.pushed': {
      next.git = { branch: str(p.branch), sha: str(p.sha), commits: num(p.commits), at: ev.created_at }
      break
    }

    case 'pr.opened': {
      next.pr = { url: str(p.url), number: num(p.number), title: str(p.title) }
      break
    }

    case 'git.sync': {
      next.items = [
        ...state.items,
        { kind: 'git', key: `g${ev.seq}`, status: str(p.status), text: gitNoteText(p) },
      ]
      break
    }

    case 'todo.updated': {
      next.todos = (p.todos as TodoItem[] | undefined) ?? []
      break
    }

    case 'run.started': {
      next.running = true
      next.awaiting = false
      if (ev.run_id && !state.runs.some((r) => r.runId === ev.run_id)) {
        next.runs = [
          ...state.runs,
          {
            runId: ev.run_id,
            status: 'running',
            attempt: num(p.attempt) || 1,
            turns: 0,
            tools: [],
            inputTokens: 0,
            outputTokens: 0,
            costUsd: 0,
            startedAt: ev.created_at,
            finishedAt: null,
          },
        ]
      } else {
        // A takeover after a runner died: same run, next attempt.
        next.runs = updateRun(state.runs, ev.run_id, (r) => ({
          ...r,
          status: 'running',
          attempt: num(p.attempt) || r.attempt,
        }))
      }
      break
    }

    case 'run.finished': {
      const status = (str(p.status, 'succeeded') as RunStatus) || 'succeeded'
      const reason = typeof p.reason === 'string' ? p.reason : undefined
      const error = typeof p.error === 'string' ? p.error : undefined
      next.running = false
      if (status === 'awaiting_input') {
        // Parked: the approval / question stays open until the user answers.
        next.awaiting = true
        next.items = state.items.map((item) =>
          item.kind === 'assistant' && item.streaming ? { ...item, streaming: false } : item,
        )
        next.runs = updateRun(state.runs, ev.run_id, (r) => ({
          ...r, status, reason, finishedAt: ev.created_at,
        }))
        break
      }
      next.awaiting = false
      next.approvals = []
      next.question = null
      // Close anything still open: drafts stop streaming, unanswered tools fail.
      next.items = state.items.map((item) =>
        item.kind === 'assistant' &&
        (item.streaming || item.tools.some((t) => t.status === 'running' || t.status === 'awaiting'))
          ? {
              ...item,
              streaming: false,
              tools: item.tools.map((t) =>
                t.status === 'running' || t.status === 'awaiting'
                  ? {
                      ...t,
                      status: 'error' as const,
                      output: 'Not finished.',
                      steps: t.steps?.map((st) =>
                        st.status === 'running' || st.status === 'awaiting'
                          ? { ...st, status: 'error' as const, output: 'Not finished.' }
                          : st,
                      ),
                    }
                  : t,
              ),
            }
          : item,
      )
      if (status !== 'succeeded' || (reason && reason !== 'done')) {
        next.items = [
          ...next.items,
          { kind: 'run', key: `r${ev.seq}`, runId: ev.run_id, status, reason, error },
        ]
      }
      next.runs = updateRun(state.runs, ev.run_id, (r) => ({
        ...r,
        status,
        reason,
        error,
        finishedAt: ev.created_at,
      }))
      break
    }

    default:
      break
  }
  return next
}
