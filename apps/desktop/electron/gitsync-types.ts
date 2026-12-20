// Shared between the main process (gitsync.ts), the preload bridge and the
// renderer. Types only: nothing here runs.

// A project's local clone, and the session it is currently following.
export interface GitSyncLink {
  projectId: string
  folder: string
  repo: string
  sessionId: string | null
  branch: string | null
  base: string | null
}

export type GitSyncState =
  | 'unlinked' // no folder for this project
  | 'detached' // linked, but not following a session
  | 'in-sync' // on the session branch, nothing to push or pull
  | 'pushing' // local commits on their way up
  | 'behind' // agent commits waiting to be pulled
  | 'blocked' // agent commits waiting, but local edits are in the way
  | 'diverged' // both sides have new commits
  | 'conflict' // rebasing local commits onto the agent's hit conflicts
  | 'error'

export interface GitSyncStatus {
  state: GitSyncState
  folder: string | null
  currentBranch: string | null
  branch: string | null
  ahead: number
  behind: number
  // Uncommitted changes in the folder (the agent can't see these).
  dirtyFiles: string[]
  // Files that stop a fast-forward of the agent's commits.
  blockingFiles: string[]
  message: string | null
}

export type AttachResult =
  | { ok: true; status: GitSyncStatus }
  | { ok: false; reason: 'dirty'; files: string[] }
  | { ok: false; reason: 'error'; message: string }

// How to clear a dirty tree before switching to the session branch.
export type AttachPrep = 'commit' | 'stash'

export type GitSyncEvent =
  | { type: 'status'; projectId: string; status: GitSyncStatus }
  | { type: 'pushed'; projectId: string; sessionId: string; sha: string }

export interface GitSyncBridge {
  get: (projectId: string) => Promise<GitSyncLink | null>
  // Opens a folder picker. Resolves null if the user cancels.
  link: (projectId: string, repo: string) => Promise<GitSyncLink | null>
  unlink: (projectId: string) => Promise<void>
  attach: (
    projectId: string,
    sessionId: string,
    branch: string,
    base: string,
    prep?: AttachPrep,
  ) => Promise<AttachResult>
  detach: (projectId: string) => Promise<void>
  status: (projectId: string) => Promise<GitSyncStatus>
  pull: (projectId: string) => Promise<GitSyncStatus>
  commitAll: (projectId: string, message: string) => Promise<GitSyncStatus>
  // Pushes local commits to `<branch>-local` for the agent to merge.
  pushForMerge: (projectId: string) => Promise<string>
  onEvent: (listener: (event: GitSyncEvent) => void) => () => void
}

export interface DesktopBridge {
  openExternal: (url: string) => Promise<void>
  gitsync: GitSyncBridge
}
