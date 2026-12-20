import type { UseGitSync } from '../hooks/useGitSync'
import type { SessionView } from '../lib/session'
import LinkedFolderChip from './LinkedFolderChip'

interface Props {
  repo: string
  branch: string | null
  base: string | null
  view: SessionView
  sync: UseGitSync
  onAskAgent: (text: string) => Promise<void>
}

function shortBranch(branch: string): string {
  // agentharness/<uuid> → agentharness/<first 8>
  const [prefix, rest] = branch.split('/', 2)
  return rest && rest.length > 12 ? `${prefix}/${rest.slice(0, 8)}…` : branch
}

/** Repo sessions: the branch, its push and PR status, the sandbox, the local folder. */
export default function SessionBar({ repo, branch, base, view, sync, onAskAgent }: Props): JSX.Element {
  const sandbox = view.sandbox
  return (
    <div className="session-bar">
      <span className="session-bar-repo" title={repo}>
        {repo}
      </span>
      {branch ? (
        <span className="branch-chip" title={`${branch} → ${base ?? 'main'}`}>
          <code>{shortBranch(branch)}</code>
          <span className="branch-arrow">→</span>
          <code>{base ?? 'main'}</code>
        </span>
      ) : (
        <span className="branch-chip muted">new branch on first message</span>
      )}
      {view.git && (
        <span className="push-chip" title={`Pushed ${view.git.sha}`}>
          ↑ {view.git.sha.slice(0, 7)}
        </span>
      )}
      {view.pr && (
        <a className="pr-chip" href={view.pr.url} target="_blank" rel="noreferrer" title={view.pr.title}>
          PR #{view.pr.number}
        </a>
      )}
      {sandbox && sandbox.status !== 'ready' && (
        <span className={`sandbox-chip ${sandbox.status}`} title={sandbox.detail}>
          {sandbox.status === 'preparing' ? 'Preparing sandbox…' : `Sandbox: ${sandbox.detail ?? sandbox.status}`}
        </span>
      )}
      <span className="session-bar-spacer" />
      <LinkedFolderChip sync={sync} canFollow={branch !== null} onAskAgent={onAskAgent} />
    </div>
  )
}
