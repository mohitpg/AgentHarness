import { useCallback, useEffect, useState } from 'react'

import ChangesPanel from './components/ChangesPanel'
import ChatPanel from './components/ChatPanel'
import DocsPanel from './components/DocsPanel'
import HealthBadge from './components/HealthBadge'
import ProjectSwitcher from './components/ProjectSwitcher'
import RepoPicker from './components/RepoPicker'
import SessionList from './components/SessionList'
import TracePanel from './components/TracePanel'
import UserMenu from './components/UserMenu'
import SettingsDialog from './components/settings/SettingsDialog'
import { useDocuments } from './hooks/useDocuments'
import { useGitSync } from './hooks/useGitSync'
import type { UseProjects } from './hooks/useProjects'
import { useSession } from './hooks/useSession'
import { getSession, updateSession } from './lib/api'
import type { AuthUser } from './lib/auth'
import type { PermissionMode, Session } from './types'
import './App.css'

// The right side hosts exactly one panel at a time (or none).
type RightPanel = 'trace' | 'docs' | 'changes'

interface Props {
  user: AuthUser
  projects: UseProjects
}

// One project's workspace. Root keys this on the active project, so switching
// projects remounts it: every hook refetches and the event stream reopens
// scoped to the new project.
function App({ user, projects }: Props): JSX.Element {
  const [activeId, setActiveId] = useState<string | null>(null)
  // A new session starts as a client-side draft: open in the composer with an
  // id, but not created on the server until its first message is sent.
  const [draftId, setDraftId] = useState<string | null>(null)
  // Bumped to refresh the session list once a draft has been persisted.
  const [sessionsRefresh, setSessionsRefresh] = useState(0)
  const [showHistory, setShowHistory] = useState(true)
  // One right-hand panel open at a time; opening another closes the current one.
  const [rightPanel, setRightPanel] = useState<RightPanel | null>('trace')
  // Filename of the source a citation points at; opens + highlights the Sources panel.
  const [highlightDoc, setHighlightDoc] = useState<string | null>(null)
  // The active session's row (branch, model, mode); null for a draft.
  const [meta, setMeta] = useState<Session | null>(null)
  // What a draft is created with; existing sessions change through PATCH.
  const [draftMode, setDraftMode] = useState<PermissionMode>('auto')
  const [draftModel, setDraftModel] = useState<string | null>(null)
  const [showSettings, setShowSettings] = useState(false)
  const project = projects.projects.find((p) => p.id === projects.activeId) ?? null

  // Open a fresh draft — on startup, via "New chat", or after the active
  // session is deleted — so one is always ready without touching the server.
  const newChat = useCallback((): void => {
    const id = crypto.randomUUID()
    setDraftId(id)
    setActiveId(id)
  }, [])

  useEffect(() => {
    newChat()
  }, [newChat])

  const isDraft = activeId !== null && activeId === draftId

  // The draft's first message created it server-side: stop treating it as a
  // draft and refresh the history list so the new session shows up.
  const handlePersisted = useCallback((): void => {
    setDraftId(null)
    setSessionsRefresh((n) => n + 1)
  }, [])

  // Empty id means "no session" (e.g. the active one was deleted) → open a draft.
  const selectSession = useCallback(
    (id: string): void => {
      if (id) setActiveId(id)
      else newChat()
    },
    [newChat],
  )

  // The session's event stream, folded into the timeline and the run trace.
  const session = useSession(activeId, {
    isDraft,
    onPersisted: handlePersisted,
    draftSettings: { model: draftModel, permission_mode: draftMode },
  })
  // Indexed-document list backing the Sources panel.
  const documents = useDocuments()

  // Refresh the history list when a run ends (titles, order, status).
  const { running } = session
  useEffect(() => {
    if (!running) setSessionsRefresh((n) => n + 1)
  }, [running])

  useEffect(() => {
    if (!activeId || isDraft) {
      setMeta(null)
      return
    }
    let live = true
    getSession(activeId)
      .then((row) => live && setMeta(row))
      .catch(() => live && setMeta(null))
    return () => {
      live = false
    }
  }, [activeId, isDraft, sessionsRefresh])

  const mode: PermissionMode = meta?.permission_mode ?? draftMode
  const model = meta ? meta.model : draftModel

  const changeMode = (next: PermissionMode): void => {
    if (!meta) setDraftMode(next)
    else void updateSession(meta.id, { permission_mode: next }).then(setMeta).catch(() => undefined)
  }

  const changeModel = (next: string | null): void => {
    if (!meta) setDraftModel(next)
    else void updateSession(meta.id, { model: next ?? '' }).then(setMeta).catch(() => undefined)
  }

  // The linked local folder, following this session's branch.
  const sync = useGitSync({
    projectId: project?.id ?? '',
    repo: project?.repo ?? null,
    sessionId: meta?.id ?? null,
    branch: meta?.work_branch ?? null,
    base: meta?.base_branch ?? null,
    agentSha: session.view.git?.sha ?? null,
  })

  const toggleRight = (panel: RightPanel): void =>
    setRightPanel((cur) => (cur === panel ? null : panel))

  const openSource = (filename: string): void => {
    setHighlightDoc(filename)
    setRightPanel('docs')
  }

  return (
    <div className="app">
      <header className="app-header">
        <div className="app-header-left">
          <span className="app-logo">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none"
              stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <polyline points="16 18 22 12 16 6" />
              <polyline points="8 6 2 12 8 18" />
            </svg>
            AgentHarness
          </span>
          <ProjectSwitcher projects={projects} />
          {project && <RepoPicker project={project} onUpdated={projects.reload} />}
        </div>
        <div className="app-header-right">
          <button
            className={`panel-toggle ${showHistory ? 'on' : ''}`}
            onClick={() => setShowHistory((v) => !v)}
            title="Toggle session history"
            aria-pressed={showHistory}
          >
            History
          </button>
          <button
            className={`panel-toggle ${rightPanel === 'trace' ? 'on' : ''}`}
            onClick={() => toggleRight('trace')}
            title="Toggle the runs panel"
            aria-pressed={rightPanel === 'trace'}
          >
            Runs
          </button>
          {project?.repo && (
            <button
              className={`panel-toggle ${rightPanel === 'changes' ? 'on' : ''}`}
              onClick={() => toggleRight('changes')}
              title="Toggle the changes panel (the session branch's diff)"
              aria-pressed={rightPanel === 'changes'}
            >
              Changes
            </button>
          )}
          <button
            className={`panel-toggle ${rightPanel === 'docs' ? 'on' : ''}`}
            onClick={() => toggleRight('docs')}
            title="Toggle indexed sources panel"
            aria-pressed={rightPanel === 'docs'}
          >
            Sources
          </button>
          <HealthBadge />
          <UserMenu user={user} onOpenSettings={() => setShowSettings(true)} />
        </div>
      </header>

      <main className="app-body">
        {showHistory && (
          <SessionList
            activeId={activeId}
            onSelect={selectSession}
            onNewChat={newChat}
            refreshSignal={sessionsRefresh}
            onCollapse={() => setShowHistory(false)}
          />
        )}
        {project && (
          <ChatPanel
            sessionId={activeId}
            session={session}
            project={project}
            branch={meta?.work_branch ?? null}
            baseBranch={meta?.base_branch ?? project.default_branch}
            mode={mode}
            model={model}
            onModeChange={changeMode}
            onModelChange={changeModel}
            sync={sync}
            onIndexed={documents.refresh}
            onOpenSource={openSource}
          />
        )}
        {rightPanel === 'trace' && (
          <TracePanel runs={session.view.runs} onCollapse={() => setRightPanel(null)} />
        )}
        {rightPanel === 'changes' && project?.repo && (
          <ChangesPanel
            sessionId={meta?.id ?? null}
            refreshKey={session.view.git?.sha ?? ''}
            onCollapse={() => setRightPanel(null)}
          />
        )}
        {rightPanel === 'docs' && (
          <DocsPanel
            documents={documents}
            highlight={highlightDoc}
            onCollapse={() => setRightPanel(null)}
          />
        )}
      </main>
      {showSettings && project && (
        <SettingsDialog project={project} onClose={() => setShowSettings(false)} />
      )}
    </div>
  )
}

export default App
