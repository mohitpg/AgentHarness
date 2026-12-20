import { useCallback, useEffect, useState } from 'react'

import type { AttachPrep, GitSyncLink, GitSyncStatus } from '../../electron/gitsync-types'
import { notifyGitPush } from '../lib/api'
import { desktop } from '../lib/desktop'

export interface UseGitSync {
  // Git sync is possible: running in the desktop app, project linked to a repo.
  available: boolean
  link: GitSyncLink | null
  status: GitSyncStatus | null
  // The folder follows the session shown now.
  following: boolean
  // Switching needs a clean tree: these files are uncommitted.
  dirtyBeforeSwitch: string[] | null
  busy: boolean
  error: string | null
  linkFolder: () => Promise<void>
  unlinkFolder: () => Promise<void>
  follow: (prep?: AttachPrep) => Promise<void>
  stopFollowing: () => Promise<void>
  pull: () => Promise<void>
  commitAll: (message: string) => Promise<void>
  // Push diverged local commits to `<branch>-local`; returns that branch.
  pushForMerge: () => Promise<string | null>
}

interface Options {
  projectId: string
  repo: string | null
  sessionId: string | null
  branch: string | null
  base: string | null
  // The sha of the agent's last push (from the session's git.pushed events).
  agentSha: string | null
}

/** The project's local folder and its sync with the current session's branch. */
export function useGitSync({ projectId, repo, sessionId, branch, base, agentSha }: Options): UseGitSync {
  const bridge = desktop?.gitsync ?? null
  const available = bridge !== null && repo !== null
  const [link, setLink] = useState<GitSyncLink | null>(null)
  const [status, setStatus] = useState<GitSyncStatus | null>(null)
  const [dirtyBeforeSwitch, setDirty] = useState<string[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const following = link !== null && sessionId !== null && link.sessionId === sessionId

  const run = useCallback(async <T,>(work: () => Promise<T>): Promise<T | null> => {
    setBusy(true)
    setError(null)
    try {
      return await work()
    } catch (err) {
      setError(err instanceof Error ? err.message.replace(/^Error invoking remote method '[^']+': (Error: )?/, '') : String(err))
      return null
    } finally {
      setBusy(false)
    }
  }, [])

  // The saved link for this project.
  useEffect(() => {
    if (!bridge || !repo) return
    let live = true
    void bridge.get(projectId).then((l) => live && setLink(l))
    return () => {
      live = false
    }
  }, [bridge, projectId, repo])

  // Status pushes from the main process, and local pushes to report to the API.
  useEffect(() => {
    if (!bridge) return
    return bridge.onEvent((event) => {
      if (event.projectId !== projectId) return
      if (event.type === 'status') setStatus(event.status)
      else if (event.type === 'pushed') void notifyGitPush(event.sessionId, event.sha).catch(() => undefined)
    })
  }, [bridge, projectId])

  const attach = useCallback(
    async (prep?: AttachPrep): Promise<void> => {
      if (!bridge || !sessionId || !branch || !base) return
      const result = await run(() => bridge.attach(projectId, sessionId, branch, base, prep))
      if (!result) return
      if (result.ok) {
        setDirty(null)
        setStatus(result.status)
        setLink(await bridge.get(projectId))
      } else if (result.reason === 'dirty') {
        setDirty(result.files)
      } else {
        setError(result.message)
      }
    },
    [bridge, projectId, sessionId, branch, base, run],
  )

  // Reopening a session the folder already follows: catch up (launch, reconnect).
  useEffect(() => {
    setDirty(null)
    if (following) void attach()
    else if (bridge && link) void bridge.status(projectId).then(setStatus)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [following, sessionId, link?.folder])

  // The agent pushed: bring its commits down.
  useEffect(() => {
    if (!bridge || !following || !agentSha) return
    void run(() => bridge.pull(projectId)).then((s) => s && setStatus(s))
  }, [bridge, following, agentSha, projectId, run])

  const linkFolder = useCallback(async (): Promise<void> => {
    if (!bridge || !repo) return
    const linked = await run(() => bridge.link(projectId, repo))
    if (linked) {
      setLink(linked)
      setStatus(await bridge.status(projectId))
    }
  }, [bridge, projectId, repo, run])

  const unlinkFolder = useCallback(async (): Promise<void> => {
    if (!bridge) return
    await run(() => bridge.unlink(projectId))
    setLink(null)
    setStatus(null)
  }, [bridge, projectId, run])

  const stopFollowing = useCallback(async (): Promise<void> => {
    if (!bridge) return
    await run(() => bridge.detach(projectId))
    setLink(await bridge.get(projectId))
    setStatus(await bridge.status(projectId))
  }, [bridge, projectId, run])

  const pull = useCallback(async (): Promise<void> => {
    if (!bridge) return
    const s = await run(() => bridge.pull(projectId))
    if (s) setStatus(s)
  }, [bridge, projectId, run])

  const commitAll = useCallback(
    async (message: string): Promise<void> => {
      if (!bridge) return
      const s = await run(() => bridge.commitAll(projectId, message))
      if (s) setStatus(s)
      else throw new Error('Commit failed')
    },
    [bridge, projectId, run],
  )

  const pushForMerge = useCallback(
    (): Promise<string | null> => (bridge ? run(() => bridge.pushForMerge(projectId)) : Promise.resolve(null)),
    [bridge, projectId, run],
  )

  return {
    available,
    link,
    status,
    following,
    dirtyBeforeSwitch,
    busy,
    error,
    linkFolder,
    unlinkFolder,
    follow: attach,
    stopFollowing,
    pull,
    commitAll,
    pushForMerge,
  }
}
