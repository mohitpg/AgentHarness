import { useCallback, useEffect, useState } from 'react'

import { getSessionDiff } from '../lib/api'
import type { DiffFile, SessionDiff } from '../types'

interface Props {
  sessionId: string | null
  // Changes when the agent pushes (refetch then).
  refreshKey: string
  onCollapse?: () => void
}

function PatchView({ patch }: { patch: string }): JSX.Element {
  return (
    <pre className="diff-patch">
      {patch.split('\n').map((line, i) => {
        const kind = line.startsWith('@@')
          ? 'hunk'
          : line.startsWith('+')
            ? 'add'
            : line.startsWith('-')
              ? 'del'
              : 'ctx'
        return (
          <span key={i} className={`diff-line ${kind}`}>
            {line || ' '}
          </span>
        )
      })}
    </pre>
  )
}

function FileRow({ file }: { file: DiffFile }): JSX.Element {
  const [open, setOpen] = useState(false)
  return (
    <div className="diff-file">
      <button className="diff-file-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span className="tool-chevron">{open ? '▾' : '▸'}</span>
        <span className={`diff-status ${file.status}`}>{file.status[0]?.toUpperCase()}</span>
        <span className="diff-name" title={file.filename}>
          {file.previous_filename ? `${file.previous_filename} → ` : ''}
          {file.filename}
        </span>
        <span className="diff-count add">+{file.additions}</span>
        <span className="diff-count del">−{file.deletions}</span>
      </button>
      {open &&
        (file.patch ? (
          <PatchView patch={file.patch} />
        ) : (
          <div className="diff-empty">No text diff (binary or too large).</div>
        ))}
    </div>
  )
}

/** The session branch against its base, as pushed to GitHub. */
export default function ChangesPanel({ sessionId, refreshKey, onCollapse }: Props): JSX.Element {
  const [diff, setDiff] = useState<SessionDiff | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const load = useCallback((): void => {
    if (!sessionId) return
    setLoading(true)
    setError(null)
    getSessionDiff(sessionId)
      .then(setDiff)
      .catch((e: Error) => setError(e.message.startsWith('404') ? null : e.message))
      .finally(() => setLoading(false))
  }, [sessionId])

  useEffect(() => {
    setDiff(null)
    load()
  }, [load, refreshKey])

  const added = diff?.files.reduce((n, f) => n + f.additions, 0) ?? 0
  const removed = diff?.files.reduce((n, f) => n + f.deletions, 0) ?? 0

  return (
    <aside className="trace changes">
      <div className="trace-header">
        <span className="trace-title">Changes</span>
        <button className="panel-collapse" title="Refresh" aria-label="Refresh changes" onClick={load}>
          ↻
        </button>
        {onCollapse && (
          <button className="panel-collapse" title="Collapse" aria-label="Collapse changes" onClick={onCollapse}>
            ›
          </button>
        )}
      </div>
      <div className="trace-body">
        {loading && !diff && <div className="trace-empty">Loading…</div>}
        {error && <div className="trace-run-error">{error}</div>}
        {diff?.note && <div className="trace-empty">{diff.note}</div>}
        {diff && !diff.note && (
          <>
            <div className="diff-summary">
              <code>{diff.head}</code> → <code>{diff.base}</code>
              <div>
                {diff.files.length} file{diff.files.length === 1 ? '' : 's'} ·{' '}
                <span className="diff-count add">+{added}</span>{' '}
                <span className="diff-count del">−{removed}</span> · {diff.ahead_by} commit
                {diff.ahead_by === 1 ? '' : 's'}
                {diff.behind_by > 0 && ` · ${diff.behind_by} behind`}
              </div>
              {diff.html_url && (
                <a href={diff.html_url} target="_blank" rel="noreferrer">
                  View on GitHub
                </a>
              )}
            </div>
            {diff.files.length === 0 ? (
              <div className="trace-empty">No changes yet.</div>
            ) : (
              diff.files.map((f) => <FileRow key={f.filename} file={f} />)
            )}
          </>
        )}
        <div className="diff-footnote">
          Shows what the agent has pushed. It pushes at the end of each run.
        </div>
      </div>
    </aside>
  )
}
