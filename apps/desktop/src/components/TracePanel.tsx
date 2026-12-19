import { useEffect, useRef } from 'react'

import type { RunTrace } from '../lib/session'
import { ToolCard } from './MessageContent'

interface Props {
  runs: RunTrace[]
  onCollapse?: () => void
}

function duration(run: RunTrace): string | null {
  if (!run.startedAt || !run.finishedAt) return null
  const ms = new Date(run.finishedAt).getTime() - new Date(run.startedAt).getTime()
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`
}

function RunCard({ run, index }: { run: RunTrace; index: number }): JSX.Element {
  const took = duration(run)
  const tokens = run.inputTokens + run.outputTokens
  const calls = run.tools.length
  return (
    <div className={`trace-run ${run.status}`}>
      <div className="trace-run-head">
        <span className="trace-run-title">Run {index + 1}</span>
        <span className={`trace-run-status ${run.status}`}>{run.status}</span>
        {run.attempt > 1 && <span className="trace-run-summary">attempt {run.attempt}</span>}
      </div>
      <div className="trace-run-summary">
        {run.turns} turn{run.turns === 1 ? '' : 's'} · {calls} tool call{calls === 1 ? '' : 's'} ·{' '}
        {tokens} tok
        {run.costUsd > 0 && ` · $${run.costUsd.toFixed(4)}`}
        {took && ` · ${took}`}
      </div>
      {calls === 0 ? (
        run.status === 'running' && <div className="trace-run-pending">thinking…</div>
      ) : (
        <div className="tool-list">
          {run.tools.map((t) => (
            <ToolCard key={t.callId} tool={t} />
          ))}
        </div>
      )}
      {run.error && <div className="trace-run-error">{run.error}</div>}
      {run.reason && run.reason !== 'done' && !run.error && (
        <div className="trace-run-error">{run.reason.replace('_', ' ')}</div>
      )}
    </div>
  )
}

export default function TracePanel({ runs, onCollapse }: Props): JSX.Element {
  const scrollRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight })
  }, [runs])

  return (
    <aside className="trace">
      <div className="trace-header">
        <span className="trace-title">Runs</span>
        {onCollapse && (
          <button className="panel-collapse" title="Collapse" aria-label="Collapse runs" onClick={onCollapse}>
            ›
          </button>
        )}
      </div>
      <div className="trace-body" ref={scrollRef}>
        {runs.length === 0 ? (
          <div className="trace-empty">Send a message to see each run, its tool calls and cost.</div>
        ) : (
          runs.map((run, i) => <RunCard key={run.runId} run={run} index={i} />)
        )}
      </div>
    </aside>
  )
}
