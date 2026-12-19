import { useCallback, useEffect, useState } from 'react'

import ChatPanel from './components/ChatPanel'
import DocsPanel from './components/DocsPanel'
import HealthBadge from './components/HealthBadge'
import ProjectSwitcher from './components/ProjectSwitcher'
import SessionList from './components/SessionList'
import TracePanel from './components/TracePanel'
import UserMenu from './components/UserMenu'
import { useDocuments } from './hooks/useDocuments'
import type { UseProjects } from './hooks/useProjects'
import { useSession } from './hooks/useSession'
import type { AuthUser } from './lib/auth'
import './App.css'

// The right side hosts exactly one panel at a time (or none).
type RightPanel = 'trace' | 'docs'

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
  const session = useSession(activeId, { isDraft, onPersisted: handlePersisted })
  // Indexed-document list backing the Sources panel.
  const documents = useDocuments()

  // Refresh the history list when a run ends (titles, order, status).
  const { running } = session
  useEffect(() => {
    if (!running) setSessionsRefresh((n) => n + 1)
  }, [running])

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
          <button
            className={`panel-toggle ${rightPanel === 'docs' ? 'on' : ''}`}
            onClick={() => toggleRight('docs')}
            title="Toggle indexed sources panel"
            aria-pressed={rightPanel === 'docs'}
          >
            Sources
          </button>
          <HealthBadge />
          <UserMenu user={user} />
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
        <ChatPanel
          sessionId={activeId}
          session={session}
          onIndexed={documents.refresh}
          onOpenSource={openSource}
        />
        {rightPanel === 'trace' && (
          <TracePanel runs={session.view.runs} onCollapse={() => setRightPanel(null)} />
        )}
        {rightPanel === 'docs' && (
          <DocsPanel
            documents={documents}
            highlight={highlightDoc}
            onCollapse={() => setRightPanel(null)}
          />
        )}
      </main>
    </div>
  )
}

export default App
