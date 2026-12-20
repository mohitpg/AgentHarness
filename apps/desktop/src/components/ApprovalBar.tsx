import { useState } from 'react'

import type { PendingApproval, PendingQuestion } from '../lib/session'

interface Props {
  approvals: PendingApproval[]
  question: PendingQuestion | null
  // The run parked (nobody answered in time); answering resumes it.
  parked: boolean
  onApprove: (callId: string, decision: 'allow' | 'deny', remember?: boolean) => Promise<void>
  // ask_user is answered by sending a message.
  onAnswer: (text: string) => Promise<void>
}

const TOOL_LABEL: Record<string, string> = {
  bash: 'Run a command',
  write: 'Write a file',
  edit: 'Edit a file',
  create_pull_request: 'Open a pull request',
}

function details(raw: string): { summary: string; pretty: string } {
  try {
    const args = JSON.parse(raw) as Record<string, unknown>
    const first = ['command', 'title', 'path', 'url']
      .map((k) => args[k])
      .find((v): v is string => typeof v === 'string')
    return { summary: first ?? '', pretty: JSON.stringify(args, null, 2) }
  } catch {
    return { summary: '', pretty: raw }
  }
}

function ApprovalCard({
  approval,
  onApprove,
}: {
  approval: PendingApproval
  onApprove: Props['onApprove']
}): JSX.Element {
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const { summary, pretty } = details(approval.arguments)

  const answer = async (decision: 'allow' | 'deny', remember = false): Promise<void> => {
    setBusy(true)
    try {
      await onApprove(approval.callId, decision, remember)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="approval-card">
      <div className="approval-head">
        <span className="approval-icon" aria-hidden>✋</span>
        <span className="approval-title">{TOOL_LABEL[approval.name] ?? approval.name}</span>
        {approval.reason && <span className="approval-reason">{approval.reason}</span>}
      </div>
      {summary && <code className="approval-summary">{summary}</code>}
      <button className="approval-toggle" onClick={() => setOpen((o) => !o)}>
        {open ? 'Hide details' : 'Details'}
      </button>
      {open && <pre className="approval-args">{pretty}</pre>}
      <div className="approval-actions">
        <button className="approve" disabled={busy} onClick={() => void answer('allow')}>
          Allow
        </button>
        <button
          className="approve-session"
          disabled={busy}
          title={`Don't ask again for ${approval.name} in this session`}
          onClick={() => void answer('allow', true)}
        >
          Allow for this session
        </button>
        <button className="deny" disabled={busy} onClick={() => void answer('deny')}>
          Deny
        </button>
      </div>
    </div>
  )
}

/** What the agent is waiting on: tool approvals and ask_user questions. */
export default function ApprovalBar({ approvals, question, parked, onApprove, onAnswer }: Props): JSX.Element | null {
  const [busy, setBusy] = useState(false)
  if (approvals.length === 0 && !question) return null

  const answer = async (text: string): Promise<void> => {
    setBusy(true)
    try {
      await onAnswer(text)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="approval-bar">
      {parked && (
        <div className="approval-parked">The agent paused while waiting. Answer to resume it.</div>
      )}
      {approvals.map((a) => (
        <ApprovalCard key={a.callId} approval={a} onApprove={onApprove} />
      ))}
      {question && (
        <div className="question-card">
          <div className="question-text">{question.question}</div>
          {question.options.length > 0 ? (
            <div className="question-options">
              {question.options.map((o) => (
                <button key={o} disabled={busy} onClick={() => void answer(o)}>
                  {o}
                </button>
              ))}
            </div>
          ) : null}
          <div className="question-hint">Or type your answer below.</div>
        </div>
      )}
    </div>
  )
}
