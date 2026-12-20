import { useEffect, useRef, useState } from 'react'

import type { UseGitSync } from '../hooks/useGitSync'
import type { UseSession } from '../hooks/useSession'
import { listDocuments, uploadAttachment, uploadDocument } from '../lib/api'
import { fileToDataUri, type Attachment } from '../lib/images'
import type { PermissionMode, Project, RagDocument } from '../types'
import ApprovalBar from './ApprovalBar'
import Dropdown from './Dropdown'
import { AssistantMessage, GitNote, RunNote, UserMessage } from './MessageContent'
import SessionBar from './SessionBar'
import { ModelPicker, ModePicker } from './SessionControls'

const IMAGE_ACCEPT = 'image/png,image/jpeg,image/gif,image/webp,image/bmp'
const DOC_ACCEPT =
  '.txt,.md,.markdown,.pdf,.py,.js,.ts,.tsx,.json,.csv,.rst,.html,text/*,application/pdf'

// A local-only unique id for an attachment chip (React key + in-place update).
// Not `crypto.randomUUID()` — that needs a secure context the renderer may lack.
let _attachmentSeq = 0
function newLocalId(): string {
  _attachmentSeq += 1
  return `att-${Date.now()}-${_attachmentSeq}`
}

interface Props {
  sessionId: string | null
  session: UseSession
  project: Project
  // The session's branch (repo projects; null for a draft until its first message).
  branch: string | null
  baseBranch: string | null
  mode: PermissionMode
  model: string | null
  onModeChange: (mode: PermissionMode) => void
  onModelChange: (model: string | null) => void
  sync: UseGitSync
  // Called when an upload finishes indexing, so the Sources panel can refresh.
  onIndexed?: () => void
  // Called when a citation in an answer is clicked (filename of the source).
  onOpenSource?: (filename: string) => void
}

type UploadState =
  | { kind: 'idle' }
  | { kind: 'indexing'; filename: string; progress: number; message: string }
  | { kind: 'done'; filename: string; chunks: number }
  | { kind: 'error'; message: string }

// Poll the document list until the runner finishes indexing ``id``. The first
// index also downloads the embedding model, so allow a generous timeout.
async function pollDocument(id: string, onTick: (d: RagDocument) => void): Promise<RagDocument> {
  const deadline = Date.now() + 300_000
  for (;;) {
    const doc = (await listDocuments()).find((d) => d.id === id)
    if (!doc) throw new Error('Document was deleted')
    onTick(doc)
    if (doc.status === 'ready' || doc.status === 'failed') return doc
    if (Date.now() > deadline) throw new Error('Indexing timed out')
    await new Promise((r) => setTimeout(r, 1200))
  }
}

export default function ChatPanel({
  sessionId,
  session,
  project,
  branch,
  baseBranch,
  mode,
  model,
  onModeChange,
  onModelChange,
  sync,
  onIndexed,
  onOpenSource,
}: Props): JSX.Element {
  const { view, running, error, send, stop, approve } = session
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [upload, setUpload] = useState<UploadState>({ kind: 'idle' })
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const scrollRef = useRef<HTMLDivElement>(null)
  const docRef = useRef<HTMLInputElement>(null)
  const imageRef = useRef<HTMLInputElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  // The composer's height at rows={2}, captured once on first measure. The
  // textarea auto-grows up to 4× this, then scrolls.
  const baseComposerHeightRef = useRef<number | null>(null)
  // Keep the view pinned to the bottom while the user sits there; let go the
  // moment they scroll up. A ref so a scroll event doesn't re-render.
  const stickToBottomRef = useRef(true)

  useEffect(() => {
    const el = textareaRef.current
    if (!el) return
    if (baseComposerHeightRef.current == null) baseComposerHeightRef.current = el.offsetHeight
    const base = baseComposerHeightRef.current
    el.style.height = 'auto'
    const style = getComputedStyle(el)
    const borderY = parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth)
    const needed = el.scrollHeight + borderY
    const max = base * 4
    el.style.height = `${Math.min(Math.max(needed, base), max)}px`
    el.style.overflowY = needed > max ? 'auto' : 'hidden'
  }, [input])

  useEffect(() => {
    if (!stickToBottomRef.current) return
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight })
  }, [view.items])

  const onScroll = (e: React.UIEvent<HTMLDivElement>): void => {
    const el = e.currentTarget
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24
  }

  const uploadingAttachments = attachments.some((a) => a.status === 'uploading')
  const canSend =
    !sending &&
    !uploadingAttachments &&
    !attachments.some((a) => a.status === 'error') &&
    (input.trim().length > 0 || attachments.length > 0)

  // Uncommitted edits in the linked folder: the agent only sees commits.
  const uncommitted = sync.following ? (sync.status?.dirtyFiles ?? []) : []

  // Sending while the agent works is allowed: the message steers the run.
  const submit = async (commitFirst = false): Promise<void> => {
    if (!canSend) return
    const ids = attachments.flatMap((a) => (a.id ? [a.id] : []))
    const text = input
    setSending(true)
    try {
      if (commitFirst) {
        const subject = text.trim().split('\n')[0]?.slice(0, 60) || 'Changes for the agent'
        await sync.commitAll(subject)
      }
      await send(text, ids)
      setInput('')
      setAttachments([])
      stickToBottomRef.current = true
    } catch {
      /* error shown below the composer; keep the draft */
    } finally {
      setSending(false)
    }
  }

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>): void => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void submit()
    }
  }

  const patchAttachment = (localId: string, patch: Partial<Attachment>): void => {
    setAttachments((prev) => prev.map((a) => (a.localId === localId ? { ...a, ...patch } : a)))
  }

  const addImageFiles = async (files: Iterable<File>): Promise<void> => {
    const imgs = [...files].filter((f) => f.type.startsWith('image/'))
    const next: Attachment[] = await Promise.all(
      imgs.map(async (f) => ({
        localId: newLocalId(),
        file: f,
        dataUri: await fileToDataUri(f),
        name: f.name || 'pasted-image',
        status: 'uploading' as const,
      })),
    )
    if (next.length === 0) return
    setAttachments((prev) => [...prev, ...next])
    for (const a of next) {
      void uploadAttachment(a.file, sessionId)
        .then((res) => patchAttachment(a.localId, { status: 'done', id: res.id }))
        .catch((err) =>
          patchAttachment(a.localId, {
            status: 'error',
            error: err instanceof Error ? err.message : 'Upload failed',
          }),
        )
    }
  }

  const onPaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    const files = [...e.clipboardData.items]
      .filter((it) => it.kind === 'file' && it.type.startsWith('image/'))
      .map((it) => it.getAsFile())
      .filter((f): f is File => f !== null)
    if (files.length === 0) return
    e.preventDefault()
    void addImageFiles(files)
  }

  const onImageSelected = (e: React.ChangeEvent<HTMLInputElement>): void => {
    // Copy the files out first: resetting `value` empties the live FileList.
    const files = e.target.files ? [...e.target.files] : []
    e.target.value = ''
    if (files.length) void addImageFiles(files)
  }

  const removeAttachment = (localId: string): void => {
    setAttachments((prev) => prev.filter((a) => a.localId !== localId))
  }

  const onFileSelected = async (e: React.ChangeEvent<HTMLInputElement>): Promise<void> => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    setUpload({ kind: 'indexing', filename: file.name, progress: 0, message: 'Queued' })
    try {
      const doc = await uploadDocument(file, sessionId)
      const final = await pollDocument(doc.id, (d) =>
        setUpload({ kind: 'indexing', filename: file.name, progress: d.progress, message: d.status }),
      )
      if (final.status === 'ready') {
        setUpload({ kind: 'done', filename: file.name, chunks: final.num_chunks })
        onIndexed?.()
      } else {
        setUpload({ kind: 'error', message: final.error ?? 'Indexing failed' })
      }
    } catch (err) {
      setUpload({ kind: 'error', message: err instanceof Error ? err.message : 'Upload failed' })
    }
  }

  if (!sessionId) {
    return (
      <section className="chat empty-state">
        <p>Select a session or start a new one.</p>
      </section>
    )
  }

  const uploading = upload.kind === 'indexing'
  const todos = view.todos
  const lastItem = view.items[view.items.length - 1]
  const waiting = running && (lastItem === undefined || lastItem.kind === 'user')

  return (
    <section className="chat">
      {project.repo && (
        <SessionBar
          repo={project.repo}
          branch={branch}
          base={baseBranch}
          view={view}
          sync={sync}
          onAskAgent={(text) => send(text)}
        />
      )}
      <div className="messages" ref={scrollRef} onScroll={onScroll}>
        {view.items.map((item) => {
          if (item.kind === 'run') return <RunNote key={item.key} item={item} />
          if (item.kind === 'git') return <GitNote key={item.key} item={item} />
          return (
            <div key={item.key} className={`message ${item.kind}`}>
              <div className="message-role">{item.kind}</div>
              <div className="message-content">
                {item.kind === 'user' ? (
                  <UserMessage item={item} />
                ) : (
                  <AssistantMessage item={item} onOpenSource={onOpenSource} />
                )}
              </div>
            </div>
          )
        })}
        {waiting && (
          <div className="run-working">
            {view.sandbox?.status === 'preparing' ? 'Preparing the sandbox…' : 'Working…'}
          </div>
        )}
      </div>

      <ApprovalBar
        approvals={view.approvals}
        question={view.question}
        parked={view.awaiting}
        onApprove={approve}
        onAnswer={(text) => send(text)}
      />

      {todos.length > 0 && (
        <div className="todo-panel">
          {todos.map((t, i) => (
            <div key={i} className={`todo ${t.status}`}>
              <span className="todo-mark" aria-hidden>
                {t.status === 'completed' ? '☑' : t.status === 'in_progress' ? '▶' : '☐'}
              </span>
              {t.content}
            </div>
          ))}
        </div>
      )}

      {upload.kind !== 'idle' && (
        <div className={`upload-status ${upload.kind}`}>
          <div className="upload-status-inner">
            {upload.kind === 'indexing' && (
              <span>
                Indexing {upload.filename}… {upload.progress}% · {upload.message}
              </span>
            )}
            {upload.kind === 'done' && (
              <span>✓ Indexed {upload.filename} — {upload.chunks} chunk{upload.chunks === 1 ? '' : 's'}</span>
            )}
            {upload.kind === 'error' && <span>⚠ {upload.message}</span>}
          </div>
        </div>
      )}

      <div className="composer">
        {uncommitted.length > 0 && (
          <div className="uncommitted-note">
            {uncommitted.length} uncommitted file{uncommitted.length === 1 ? '' : 's'} won't be seen
            by the agent.
            <button
              type="button"
              disabled={!canSend || sync.busy}
              onClick={() => void submit(true)}
              title="Commit everything in the folder, push it, then send the message"
            >
              Commit and send
            </button>
          </div>
        )}
        <input ref={docRef} type="file" accept={DOC_ACCEPT} style={{ display: 'none' }} onChange={onFileSelected} />
        <input
          ref={imageRef}
          type="file"
          accept={IMAGE_ACCEPT}
          multiple
          style={{ display: 'none' }}
          onChange={onImageSelected}
        />
        {attachments.length > 0 && (
          <div className="attachments">
            {attachments.map((a) => (
              <span
                className={`attachment-chip ${a.status}`}
                key={a.localId}
                title={a.status === 'error' ? a.error ?? 'Upload failed' : a.name}
              >
                <img className="attachment-thumb" src={a.dataUri} alt="" />
                <span className="attachment-name">{a.name}</span>
                <span className="attachment-status" aria-hidden>
                  {a.status === 'uploading' ? '…' : a.status === 'done' ? '✓' : '⚠'}
                </span>
                <button
                  type="button"
                  className="attachment-remove"
                  onClick={() => removeAttachment(a.localId)}
                  aria-label={`Remove ${a.name}`}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}
        <div className="composer-inner">
          <Dropdown
            className="attach"
            menuClassName="attach-menu"
            menuLabel="Attach"
            trigger={({ open, toggle }) => (
              <button
                type="button"
                className="composer-upload"
                onClick={toggle}
                disabled={uploading}
                title="Attach an image or document"
                aria-label="Attach"
                aria-haspopup="menu"
                aria-expanded={open}
              >
                {uploading ? (
                  '…'
                ) : (
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                    strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48" />
                  </svg>
                )}
              </button>
            )}
          >
            {({ close }) => (
              <>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    close()
                    imageRef.current?.click()
                  }}
                >
                  Attach image
                  <span className="attach-menu-hint">the agent can look at it</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    close()
                    docRef.current?.click()
                  }}
                >
                  Upload document
                  <span className="attach-menu-hint">index into the project's knowledge base</span>
                </button>
              </>
            )}
          </Dropdown>
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={onKeyDown}
            onPaste={onPaste}
            placeholder={
              running
                ? 'Agent is working — a message now steers it'
                : 'Send a message…  (Enter to send, Shift+Enter for newline)'
            }
            rows={2}
          />
          {running && (
            <button className="stop-button" onClick={() => void stop()} title="Stop the agent">
              Stop
            </button>
          )}
          <button onClick={() => void submit()} disabled={!canSend}>
            {sending ? '…' : 'Send'}
          </button>
        </div>
        <div className="composer-controls">
          <ModePicker mode={mode} onChange={onModeChange} />
          <ModelPicker model={model} onChange={onModelChange} />
          {mode === 'plan' && <span className="composer-hint">Plan mode: the agent only reads.</span>}
        </div>
        {error && <div className="composer-error">⚠ {error}</div>}
      </div>
    </section>
  )
}
