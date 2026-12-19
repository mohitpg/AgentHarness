// Folds a session's event stream into what the UI shows: the chat timeline,
// the task list and a per-run trace. One reducer replaces the old useChat,
// useTasks and trace.ts. Events are replayed from seq 0 on open and tailed
// live after that; anything at or below `lastSeq` is a duplicate and ignored.

import type { AttachmentRef, SessionEvent, TodoItem, ToolCallPayload } from '../types'

export type ToolStatus = 'running' | 'done' | 'error'
export type RunStatus = 'running' | 'succeeded' | 'failed' | 'cancelled'

export interface ToolItem {
  callId: string
  name: string
  arguments: string
  status: ToolStatus
  output?: string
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

export type TimelineItem = UserItem | AssistantItem | RunNoteItem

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
  todos: TodoItem[]
  runs: RunTrace[]
}

export const emptySession: SessionView = {
  lastSeq: 0,
  items: [],
  running: false,
  todos: [],
  runs: [],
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

function patchTool(items: TimelineItem[], callId: string, patch: Partial<ToolItem>): TimelineItem[] {
  for (let i = items.length - 1; i >= 0; i--) {
    const item = items[i]
    if (item.kind !== 'assistant' || !item.tools.some((t) => t.callId === callId)) continue
    const next = items.slice()
    next[i] = {
      ...item,
      tools: item.tools.map((t) => (t.callId === callId ? { ...t, ...patch } : t)),
    }
    return next
  }
  return items
}

const REASON_TEXT: Record<string, string> = {
  cancelled: 'Stopped.',
  turn_limit: 'Stopped: reached the turn limit for one run.',
  cost_limit: 'Stopped: reached the cost limit for one run.',
  time_limit: 'Stopped: reached the time limit for one run.',
  repeated_calls: 'Stopped: the agent kept repeating the same tool call.',
}

export function runNoteText(note: RunNoteItem): string {
  if (note.status === 'failed') return `Run failed${note.error ? `: ${note.error}` : '.'}`
  return REASON_TEXT[note.reason ?? ''] ?? `Run ${note.status}.`
}

export function applyEvent(state: SessionView, ev: SessionEvent): SessionView {
  if (ev.seq != null && ev.seq <= state.lastSeq) return state
  if (ev.agent_id !== 'main' && ev.type !== 'user.message') {
    return ev.seq != null ? { ...state, lastSeq: ev.seq } : state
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
      // A run is queued for it, or the active run picks it up.
      next.running = true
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
      break
    }

    case 'todo.updated': {
      next.todos = (p.todos as TodoItem[] | undefined) ?? []
      break
    }

    case 'run.started': {
      next.running = true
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
      // Close anything still open: drafts stop streaming, unanswered tools fail.
      next.items = state.items.map((item) =>
        item.kind === 'assistant' && (item.streaming || item.tools.some((t) => t.status === 'running'))
          ? {
              ...item,
              streaming: false,
              tools: item.tools.map((t) =>
                t.status === 'running' ? { ...t, status: 'error' as const, output: 'Not finished.' } : t,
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
