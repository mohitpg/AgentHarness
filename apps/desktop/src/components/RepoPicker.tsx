import { useCallback, useEffect, useMemo, useState } from 'react'

import { githubConnectUrl, githubStatus, listRepos, updateProject } from '../lib/api'
import { openExternal } from '../lib/desktop'
import type { GitHubStatus, Project, Repo } from '../types'
import Dropdown from './Dropdown'

interface Props {
  project: Project
  onUpdated: () => void
}

/**
 * Header chip for the project's GitHub repository. Linking one gives every new
 * session in the project a sandbox with the repo cloned and its own branch.
 */
export default function RepoPicker({ project, onUpdated }: Props): JSX.Element {
  const [status, setStatus] = useState<GitHubStatus | null>(null)
  const [repos, setRepos] = useState<Repo[] | null>(null)
  const [filter, setFilter] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = useCallback((): void => {
    setError(null)
    githubStatus()
      .then((s) => {
        setStatus(s)
        if (s.configured && s.installations.length > 0) {
          listRepos()
            .then(setRepos)
            .catch((e: Error) => setError(e.message))
        } else {
          setRepos([])
        }
      })
      .catch((e: Error) => setError(e.message))
  }, [])

  // After connecting in the browser, coming back to the app picks it up.
  useEffect(() => {
    const onFocus = (): void => {
      if (status && status.installations.length === 0) refresh()
    }
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [status, refresh])

  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (repos ?? []).filter((r) => !q || r.full_name.toLowerCase().includes(q)).slice(0, 100)
  }, [repos, filter])

  const connect = async (): Promise<void> => {
    setError(null)
    try {
      openExternal(await githubConnectUrl())
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not start connecting GitHub')
    }
  }

  const link = async (repo: Repo | null, close: () => void): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      await updateProject(
        project.id,
        repo ? { repo: repo.full_name, installation_id: repo.installation_id } : { repo: '' },
      )
      close()
      onUpdated()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not link the repository')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dropdown
      menuClassName="dropdown-menu-down repo-menu"
      menuLabel="Repository"
      trigger={({ open, toggle }) => (
        <button
          className={`workspace-chip repo-chip ${project.repo ? 'linked' : ''}`}
          onClick={() => {
            if (!open) refresh()
            toggle()
          }}
          aria-expanded={open}
          title={project.repo ? `Linked to ${project.repo}` : 'Link a GitHub repository'}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <circle cx="6" cy="6" r="2.5" />
            <circle cx="6" cy="18" r="2.5" />
            <circle cx="18" cy="8" r="2.5" />
            <path d="M6 8.5v7M18 10.5c0 4-6 3-11 6" />
          </svg>
          <span className="workspace-chip-name">{project.repo ?? 'No repo'}</span>
          <span className="chip-caret" aria-hidden>▾</span>
        </button>
      )}
    >
      {({ close }) => (
        <>
          <div className="menu-label">Repository</div>
          {status === null && !error && <div className="menu-label">Loading…</div>}
          {status && !status.configured && (
            <div className="menu-note">
              GitHub isn't set up on this server. An admin needs to register the GitHub App.
            </div>
          )}
          {status?.configured && status.installations.length === 0 && (
            <>
              <div className="menu-note">
                Connect GitHub and choose which repositories AgentHarness can use.
              </div>
              <button className="menu-primary" onClick={() => void connect()}>
                Connect GitHub
              </button>
            </>
          )}
          {status?.configured && status.installations.length > 0 && (
            <>
              <input
                className="model-filter"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
                placeholder="Search repositories…"
                aria-label="Search repositories"
                autoFocus
              />
              <div className="model-list">
                {repos === null && <div className="menu-label">Loading repositories…</div>}
                {shown.map((r) => (
                  <button
                    key={`${r.installation_id}:${r.full_name}`}
                    role="menuitem"
                    disabled={busy}
                    className={r.full_name === project.repo ? 'active' : undefined}
                    onClick={() => void link(r, close)}
                  >
                    {r.full_name}
                    <span className="attach-menu-hint">
                      {r.private ? 'private' : 'public'} · {r.default_branch}
                    </span>
                  </button>
                ))}
              </div>
              <div className="menu-row">
                <button onClick={() => void connect()}>Add repositories…</button>
                {project.repo && (
                  <button disabled={busy} onClick={() => void link(null, close)}>
                    Unlink
                  </button>
                )}
              </div>
            </>
          )}
          {error && <div className="menu-error">{error}</div>}
        </>
      )}
    </Dropdown>
  )
}
