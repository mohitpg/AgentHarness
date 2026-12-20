import { useEffect, useState } from 'react'

import { fetchAttachment } from '../lib/api'
import { parseAnswer } from '../lib/citations'
import {
  runNoteText,
  type AssistantItem,
  type GitNoteItem,
  type RunNoteItem,
  type ToolItem,
  type UserItem,
} from '../lib/session'
import type { AttachmentRef } from '../types'
import Markdown from './Markdown'

// An attached image, fetched with the bearer token (a bare <img src> can't send
// it) and shown through an object URL that's released on unmount.
function StoredImage({ attachment }: { attachment: AttachmentRef }): JSX.Element {
  const [src, setSrc] = useState<string | null>(null)

  useEffect(() => {
    let url: string | null = null
    let cancelled = false
    fetchAttachment(attachment.id)
      .then((blob) => {
        if (cancelled) return
        url = URL.createObjectURL(blob)
        setSrc(url)
      })
      .catch(() => {
        /* missing or not ours — leave the placeholder */
      })
    return () => {
      cancelled = true
      if (url) URL.revokeObjectURL(url)
    }
  }, [attachment.id])

  return src ? (
    <img className="message-image" src={src} alt={attachment.filename} />
  ) : (
    <span className="message-image message-image-pending" aria-label={attachment.filename} />
  )
}

export function UserMessage({ item }: { item: UserItem }): JSX.Element {
  const images = item.attachments.filter((a) => a.content_type.startsWith('image/'))
  const files = item.attachments.filter((a) => !a.content_type.startsWith('image/'))
  return (
    <>
      {item.content && <span className="message-text">{item.content}</span>}
      {images.length > 0 && (
        <div className="message-images">
          {images.map((a) => (
            <StoredImage key={a.id} attachment={a} />
          ))}
        </div>
      )}
      {files.map((a) => (
        <span key={a.id} className="message-file">📄 {a.filename}</span>
      ))}
    </>
  )
}

function prettyArgs(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2)
  } catch {
    return raw
  }
}

// One-line summary of a call, e.g. web_search "rust async traits".
function callSummary(tool: ToolItem): string {
  try {
    const args = JSON.parse(tool.arguments) as Record<string, unknown>
    if (tool.name === 'task' && typeof args.description === 'string') return args.description
    const first = Object.values(args).find((v) => typeof v === 'string') as string | undefined
    if (first) return first.length > 80 ? `${first.slice(0, 80)}…` : first
  } catch {
    /* fall through */
  }
  return ''
}

export function ToolCard({ tool }: { tool: ToolItem }): JSX.Element {
  const [open, setOpen] = useState(false)
  const icon =
    tool.status === 'running'
      ? '⏳'
      : tool.status === 'awaiting'
        ? '✋'
        : tool.status === 'error'
          ? '✕'
          : '✓'
  const summary = callSummary(tool)
  return (
    <div className={`tool-card ${tool.status}`}>
      <button className="tool-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        <span className="tool-icon" aria-hidden>
          {icon}
        </span>
        <span className="tool-name">{tool.agent ? `${tool.name} · ${tool.agent}` : tool.name}</span>
        {summary && <span className="tool-summary">{summary}</span>}
        <span className="tool-chevron">{open ? '▾' : '▸'}</span>
      </button>
      {tool.steps && tool.steps.length > 0 && (
        <div className="tool-steps">
          {tool.steps.map((s) => (
            <ToolCard key={s.callId} tool={s} />
          ))}
        </div>
      )}
      {open && (
        <div className="tool-detail">
          <div className="tool-section-label">input</div>
          <pre>{prettyArgs(tool.arguments)}</pre>
          {tool.output !== undefined && (
            <>
              <div className="tool-section-label">{tool.status === 'error' ? 'error' : 'output'}</div>
              <pre className={tool.status === 'error' ? 'tool-error' : undefined}>{tool.output}</pre>
            </>
          )}
        </div>
      )}
    </div>
  )
}

function Reasoning({ text, live }: { text: string; live: boolean }): JSX.Element {
  const [open, setOpen] = useState(false)
  return (
    <div className={`thinking ${live ? 'active' : 'done'}`}>
      <button className="thinking-head" onClick={() => setOpen((o) => !o)}>
        <span className="thinking-chevron">{open ? '▾' : '▸'}</span>
        <span className="thinking-label">Thinking</span>
        {live ? <span className="thinking-dot" aria-hidden /> : null}
      </button>
      {open && <div className="thinking-body">{text}</div>}
    </div>
  )
}

interface AssistantProps {
  item: AssistantItem
  onOpenSource?: (filename: string) => void
}

export function AssistantMessage({ item, onOpenSource }: AssistantProps): JSX.Element {
  const { body, sources } = parseAnswer(item.content)
  return (
    <>
      {item.reasoning && <Reasoning text={item.reasoning} live={item.streaming && !item.content} />}
      {item.content ? (
        <div className="message-md">
          <Markdown content={body} streaming={item.streaming} sources={sources} onOpenSource={onOpenSource} />
        </div>
      ) : (
        item.streaming && !item.reasoning && <span className="caret">▍</span>
      )}
      {sources.length > 0 && (
        <div className="citations">
          {sources.map((s) => (
            <button
              key={s.n}
              className="citation-chip"
              title={`Open ${s.filename}`}
              onClick={() => onOpenSource?.(s.filename)}
            >
              <span className="citation-chip-n">{s.n}</span>
              <span className="citation-chip-file">{s.filename}</span>
              <span className="citation-chip-chunk">#{s.chunk}</span>
            </button>
          ))}
        </div>
      )}
      {item.tools.length > 0 && (
        <div className="tool-list">
          {item.tools.map((t) => (
            <ToolCard key={t.callId} tool={t} />
          ))}
        </div>
      )}
    </>
  )
}

export function RunNote({ item }: { item: RunNoteItem }): JSX.Element {
  return <div className={`run-note ${item.status}`}>{runNoteText(item)}</div>
}

export function GitNote({ item }: { item: GitNoteItem }): JSX.Element {
  return <div className={`run-note git ${item.status}`}>{item.text}</div>
}
