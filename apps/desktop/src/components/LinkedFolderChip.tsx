import type { UseGitSync } from '../hooks/useGitSync'
import Dropdown from './Dropdown'

interface Props {
  sync: UseGitSync
  // The session can be followed (it has a branch).
  canFollow: boolean
  // Send a message to the agent (used to ask it to merge local commits).
  onAskAgent: (text: string) => Promise<void>
}

function basename(folder: string): string {
  return folder.split(/[\\/]/).filter(Boolean).pop() ?? folder
}

function summary(sync: UseGitSync): { text: string; tone: string } {
  const st = sync.status
  if (!sync.link) return { text: 'Link folder', tone: 'off' }
  if (!sync.following || !st) return { text: basename(sync.link.folder), tone: 'off' }
  switch (st.state) {
    case 'in-sync':
      return { text: `${basename(sync.link.folder)} · in sync`, tone: 'ok' }
    case 'pushing':
      return { text: `↑${st.ahead} sending`, tone: 'busy' }
    case 'behind':
      return { text: `↓${st.behind} incoming`, tone: 'busy' }
    case 'blocked':
      return {
        text: `${st.behind} agent commit${st.behind === 1 ? '' : 's'} waiting`,
        tone: 'warn',
      }
    case 'diverged':
      return { text: `diverged ↑${st.ahead} ↓${st.behind}`, tone: 'warn' }
    case 'conflict':
      return { text: 'conflict', tone: 'error' }
    case 'error':
      return { text: 'sync error', tone: 'error' }
    default:
      return { text: basename(sync.link.folder), tone: 'off' }
  }
}

/**
 * The project's local folder and its sync with this session's branch.
 * Replaces the old workspace chip: the agent works in its own sandbox, and this
 * folder follows the session branch through git.
 */
export default function LinkedFolderChip({ sync, canFollow, onAskAgent }: Props): JSX.Element | null {
  if (!sync.available) return null
  const { text, tone } = summary(sync)
  const st = sync.status

  const askAgentToMerge = async (): Promise<void> => {
    const branch = await sync.pushForMerge()
    if (branch) {
      await onAskAgent(
        `I have local commits that conflict with yours. I pushed them to the branch \`${branch}\`. ` +
          `Fetch it (git fetch origin ${branch}), merge origin/${branch} into the session branch, ` +
          'resolve the conflicts, run the tests, and commit the merge.',
      )
    }
  }

  return (
    <Dropdown
      menuClassName="dropdown-menu-down folder-menu"
      menuLabel="Local folder"
      trigger={({ open, toggle }) => (
        <button
          className={`folder-chip ${tone}`}
          onClick={toggle}
          aria-expanded={open}
          title={sync.link ? sync.link.folder : 'Link a local clone to sync with this session'}
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" />
          </svg>
          <span>{sync.busy ? '…' : text}</span>
        </button>
      )}
    >
      {({ close }) => (
        <>
          <div className="menu-label">Local folder</div>
          {!sync.link ? (
            <>
              <div className="menu-note">
                Link your clone of the repository to get the agent's commits as they land and
                send it yours. Your own git and credentials are used.
              </div>
              <button className="menu-primary" disabled={sync.busy} onClick={() => void sync.linkFolder()}>
                Choose folder…
              </button>
            </>
          ) : (
            <>
              <div className="menu-note mono">{sync.link.folder}</div>
              {!sync.following && canFollow && (
                <button className="menu-primary" disabled={sync.busy} onClick={() => void sync.follow()}>
                  Switch folder to this session
                </button>
              )}
              {!sync.following && !canFollow && (
                <div className="menu-note">Send a message first: the session gets its branch then.</div>
              )}
              {sync.dirtyBeforeSwitch && (
                <div className="menu-warn">
                  {sync.dirtyBeforeSwitch.length} uncommitted file
                  {sync.dirtyBeforeSwitch.length === 1 ? '' : 's'} in the way. The folder must be
                  clean to switch branches.
                  <div className="menu-row">
                    <button disabled={sync.busy} onClick={() => void sync.follow('commit')}>
                      Commit and switch
                    </button>
                    <button disabled={sync.busy} onClick={() => void sync.follow('stash')}>
                      Stash and switch
                    </button>
                  </div>
                </div>
              )}
              {sync.following && st && (
                <>
                  <div className="menu-note">
                    On <code>{st.currentBranch}</code>
                    {st.ahead > 0 && ` · ${st.ahead} to send`}
                    {st.behind > 0 && ` · ${st.behind} to receive`}
                  </div>
                  {st.message && <div className="menu-warn">{st.message}</div>}
                  {st.state === 'blocked' && st.blockingFiles.length > 0 && (
                    <div className="menu-warn">
                      Your local edits are in the way of:
                      <ul className="file-list">
                        {st.blockingFiles.slice(0, 8).map((f) => (
                          <li key={f}>{f}</li>
                        ))}
                      </ul>
                      Commit or stash them, then retry.
                    </div>
                  )}
                  {st.state === 'conflict' && (
                    <button className="menu-primary" disabled={sync.busy} onClick={() => { close(); void askAgentToMerge() }}>
                      Ask the agent to merge
                    </button>
                  )}
                  <div className="menu-row">
                    <button disabled={sync.busy} onClick={() => void sync.pull()}>
                      Sync now
                    </button>
                    <button disabled={sync.busy} onClick={() => void sync.stopFollowing()}>
                      Stop following
                    </button>
                  </div>
                </>
              )}
              <div className="menu-row">
                <button disabled={sync.busy} onClick={() => void sync.linkFolder()}>
                  Change folder…
                </button>
                <button disabled={sync.busy} onClick={() => void sync.unlinkFolder()}>
                  Unlink
                </button>
              </div>
            </>
          )}
          {sync.error && <div className="menu-error">{sync.error}</div>}
        </>
      )}
    </Dropdown>
  )
}
