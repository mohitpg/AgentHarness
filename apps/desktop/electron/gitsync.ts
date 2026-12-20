// Two-way git sync between a folder on this machine and a session's branch
// (main process only).
//
// Uses the user's own `git` and credentials, so the backend never sends a token
// to the desktop. One folder per project; it follows one session at a time.
//
//   link     pick a local clone whose `origin` is the project's repo
//   attach   fetch and switch the folder to `agentharness/<session>`; needs a
//            clean tree (or commit / stash first)
//   up       a poll notices new local commits on the session branch, pushes
//            them, and tells the renderer, which notifies the API so a running
//            agent merges them between steps
//   down     on the agent's `git.pushed` (and on launch), fetch and
//            `merge --ff-only`; if local edits are in the way, report the files
//   diverged with a clean tree, rebase local commits onto the agent's; on a
//            conflict abort and offer to push them to `<branch>-local` for the
//            agent to merge
//
// Uncommitted work is never sent: the renderer shows it and offers to commit.

import { app, BrowserWindow, dialog, type OpenDialogOptions } from 'electron'
import { execFile } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'

import type {
  AttachPrep,
  AttachResult,
  GitSyncEvent,
  GitSyncLink,
  GitSyncStatus,
} from './gitsync-types'

const POLL_MS = 5_000
const FETCH_EVERY_MS = 30_000

interface GitResult {
  code: number
  stdout: string
  stderr: string
}

function git(cwd: string, args: string[], timeoutMs = 120_000): Promise<GitResult> {
  return new Promise((resolve) => {
    execFile(
      'git',
      args,
      {
        cwd,
        timeout: timeoutMs,
        maxBuffer: 20 * 1024 * 1024,
        windowsHide: true,
        env: { ...process.env, GIT_TERMINAL_PROMPT: '0', GIT_EDITOR: 'true', LC_ALL: 'C' },
      },
      (error, stdout, stderr) => {
        const code = error ? (typeof error.code === 'number' ? error.code : 1) : 0
        resolve({ code, stdout: String(stdout), stderr: String(stderr || error?.message || '') })
      },
    )
  })
}

async function gitOk(cwd: string, args: string[], timeoutMs?: number): Promise<string> {
  const r = await git(cwd, args, timeoutMs)
  if (r.code !== 0) throw new Error((r.stderr || r.stdout).trim() || `git ${args[0]} failed`)
  return r.stdout
}

// owner/name from any GitHub remote URL form, lower-cased.
export function repoFromRemote(url: string): string | null {
  const m = url
    .trim()
    .match(/github\.com[:/]+([^/\s]+)\/([^/\s]+?)(?:\.git)?\/?$/i)
  return m ? `${m[1]}/${m[2]}`.toLowerCase() : null
}

// ── persisted links ───────────────────────────────────────────────────────────
const linksFile = (): string => path.join(app.getPath('userData'), 'gitsync.json')

function loadLinks(): Record<string, GitSyncLink> {
  try {
    return JSON.parse(fs.readFileSync(linksFile(), 'utf-8')) as Record<string, GitSyncLink>
  } catch {
    return {}
  }
}

function saveLinks(links: Record<string, GitSyncLink>): void {
  try {
    fs.writeFileSync(linksFile(), JSON.stringify(links, null, 2))
  } catch (err) {
    console.warn('[gitsync] could not save links:', err)
  }
}

let links: Record<string, GitSyncLink> | null = null

function allLinks(): Record<string, GitSyncLink> {
  links ??= loadLinks()
  return links
}

function setLink(link: GitSyncLink | null, projectId: string): void {
  const all = allLinks()
  if (link) all[projectId] = link
  else delete all[projectId]
  saveLinks(all)
}

// ── one queue per project, so git commands never overlap ─────────────────────
const queues = new Map<string, Promise<unknown>>()
const pending = new Map<string, number>()

function serialized<T>(projectId: string, work: () => Promise<T>): Promise<T> {
  pending.set(projectId, (pending.get(projectId) ?? 0) + 1)
  const prev = queues.get(projectId) ?? Promise.resolve()
  const next = prev.then(work, work).finally(() => {
    pending.set(projectId, Math.max(0, (pending.get(projectId) ?? 1) - 1))
  })
  queues.set(
    projectId,
    next.catch(() => undefined),
  )
  return next
}

function emit(event: GitSyncEvent): void {
  for (const win of BrowserWindow.getAllWindows()) win.webContents.send('gitsync:event', event)
}

// ── status ────────────────────────────────────────────────────────────────────
function baseStatus(link: GitSyncLink | null): GitSyncStatus {
  return {
    state: link ? 'detached' : 'unlinked',
    folder: link?.folder ?? null,
    currentBranch: null,
    branch: link?.branch ?? null,
    ahead: 0,
    behind: 0,
    dirtyFiles: [],
    blockingFiles: [],
    message: null,
  }
}

async function dirtyFiles(folder: string): Promise<string[]> {
  const out = await git(folder, ['status', '--porcelain', '--untracked-files=normal'])
  return out.stdout
    .split('\n')
    .filter((l) => l.trim())
    .map((l) => l.slice(3).replace(/^"|"$/g, ''))
}

async function remoteExists(folder: string, branch: string): Promise<boolean> {
  return (await git(folder, ['rev-parse', '--verify', '--quiet', `refs/remotes/origin/${branch}`])).code === 0
}

async function counts(
  folder: string,
  branch: string,
  base: string | null,
): Promise<{ ahead: number; behind: number }> {
  if (!(await remoteExists(folder, branch))) {
    // Not on GitHub yet: commits since the base are ahead (the poll pushes them).
    if (!base) return { ahead: 0, behind: 0 }
    const r = await git(folder, ['rev-list', '--count', `origin/${base}..HEAD`])
    return { ahead: Number(r.stdout.trim()) || 0, behind: 0 }
  }
  const r = await git(folder, ['rev-list', '--left-right', '--count', `HEAD...origin/${branch}`])
  const [ahead, behind] = r.stdout.trim().split(/\s+/).map((n) => Number(n) || 0)
  return { ahead: ahead ?? 0, behind: behind ?? 0 }
}

async function computeStatus(link: GitSyncLink): Promise<GitSyncStatus> {
  const status = baseStatus(link)
  if (!fs.existsSync(link.folder)) {
    return { ...status, state: 'error', message: `${link.folder} no longer exists.` }
  }
  status.currentBranch = (await git(link.folder, ['rev-parse', '--abbrev-ref', 'HEAD'])).stdout.trim()
  status.dirtyFiles = await dirtyFiles(link.folder)
  if (!link.branch || status.currentBranch !== link.branch) {
    return { ...status, state: 'detached' }
  }
  if (fs.existsSync(path.join(link.folder, '.git', 'rebase-merge')) ||
      fs.existsSync(path.join(link.folder, '.git', 'rebase-apply'))) {
    return { ...status, state: 'conflict', message: 'A rebase is in progress in this folder.' }
  }
  const { ahead, behind } = await counts(link.folder, link.branch, link.base)
  status.ahead = ahead
  status.behind = behind
  status.state = ahead && behind ? 'diverged' : behind ? 'behind' : ahead ? 'pushing' : 'in-sync'
  return status
}

// ── operations ────────────────────────────────────────────────────────────────
export function getLink(projectId: string): GitSyncLink | null {
  return allLinks()[projectId] ?? null
}

export async function link(projectId: string, repo: string): Promise<GitSyncLink | null> {
  const win = BrowserWindow.getFocusedWindow()
  const options: OpenDialogOptions = {
    title: `Choose your local clone of ${repo}`,
    properties: ['openDirectory'],
  }
  const picked = win ? await dialog.showOpenDialog(win, options) : await dialog.showOpenDialog(options)
  if (picked.canceled || !picked.filePaths[0]) return null
  const chosen = picked.filePaths[0]

  const top = await git(chosen, ['rev-parse', '--show-toplevel'])
  if (top.code !== 0) throw new Error(`${chosen} is not a git repository.`)
  const folder = path.resolve(top.stdout.trim())
  const origin = (await git(folder, ['remote', 'get-url', 'origin'])).stdout.trim()
  const found = repoFromRemote(origin)
  if (!found || found !== repo.toLowerCase()) {
    throw new Error(
      `That folder's origin is ${origin || 'not set'}, not github.com/${repo}. Pick a clone of ${repo}.`,
    )
  }
  const next: GitSyncLink = { projectId, folder, repo, sessionId: null, branch: null, base: null }
  setLink(next, projectId)
  return next
}

export function unlink(projectId: string): void {
  stopPolling(projectId)
  setLink(null, projectId)
}

export function detach(projectId: string): void {
  stopPolling(projectId)
  const current = getLink(projectId)
  if (current) setLink({ ...current, sessionId: null, branch: null, base: null }, projectId)
}

export function status(projectId: string): Promise<GitSyncStatus> {
  return serialized(projectId, async () => {
    const current = getLink(projectId)
    return current ? computeStatus(current) : baseStatus(null)
  })
}

export function attach(
  projectId: string,
  sessionId: string,
  branch: string,
  base: string,
  prep?: AttachPrep,
): Promise<AttachResult> {
  return serialized(projectId, async (): Promise<AttachResult> => {
    const current = getLink(projectId)
    if (!current) return { ok: false, reason: 'error', message: 'No folder is linked.' }
    const { folder } = current
    try {
      const onBranch =
        (await git(folder, ['rev-parse', '--abbrev-ref', 'HEAD'])).stdout.trim() === branch
      if (!onBranch) {
        const dirty = await dirtyFiles(folder)
        if (dirty.length > 0) {
          if (!prep) return { ok: false, reason: 'dirty', files: dirty }
          if (prep === 'stash') {
            await gitOk(folder, ['stash', 'push', '--include-untracked', '-m', `AgentHarness: before ${branch}`])
          } else {
            await gitOk(folder, ['add', '-A'])
            await gitOk(folder, ['commit', '-m', 'Work in progress (before switching to an AgentHarness session)'])
          }
        }
        await gitOk(folder, ['fetch', '--prune', 'origin'], 300_000)
        const hasLocal = (await git(folder, ['rev-parse', '--verify', '--quiet', `refs/heads/${branch}`])).code === 0
        if (hasLocal) {
          await gitOk(folder, ['switch', branch])
        } else if (await remoteExists(folder, branch)) {
          await gitOk(folder, ['switch', '-c', branch, `origin/${branch}`])
        } else {
          await gitOk(folder, ['switch', '-c', branch, `origin/${base}`])
        }
      }
      setLink({ ...current, sessionId, branch, base }, projectId)
      startPolling(projectId)
      const synced = await pullLocked(projectId)
      return { ok: true, status: synced }
    } catch (err) {
      return { ok: false, reason: 'error', message: err instanceof Error ? err.message : String(err) }
    }
  })
}

export function pull(projectId: string): Promise<GitSyncStatus> {
  return serialized(projectId, () => pullLocked(projectId))
}

// Fetch, then bring the folder level with the session branch without losing
// anything: fast-forward, or rebase local commits when both sides moved.
async function pullLocked(projectId: string): Promise<GitSyncStatus> {
  const current = getLink(projectId)
  if (!current?.branch) return baseStatus(current)
  const { folder, branch } = current
  await git(folder, ['fetch', '--prune', 'origin'], 300_000)
  let st = await computeStatus(current)
  if (st.state === 'behind') {
    const r = await git(folder, ['merge', '--ff-only', `origin/${branch}`])
    if (r.code !== 0) {
      return { ...st, state: 'blocked', blockingFiles: overwrittenFiles(r.stderr), message: firstLine(r.stderr) }
    }
    st = await computeStatus(current)
  } else if (st.state === 'diverged') {
    if (st.dirtyFiles.length > 0) {
      return { ...st, message: 'Commit or stash your local edits to combine your commits with the agent’s.' }
    }
    const r = await git(folder, ['rebase', `origin/${branch}`])
    if (r.code !== 0) {
      await git(folder, ['rebase', '--abort'])
      return { ...(await computeStatus(current)), state: 'conflict', message: 'Your commits conflict with the agent’s.' }
    }
    st = await computeStatus(current)
  }
  if (st.state === 'pushing') st = await pushLocked(current, st)
  emit({ type: 'status', projectId, status: st })
  return st
}

// Push local commits on the session branch (never forced) and announce them.
async function pushLocked(current: GitSyncLink, st: GitSyncStatus): Promise<GitSyncStatus> {
  if (!current.branch || !current.sessionId || st.ahead === 0) return st
  const r = await git(current.folder, ['push', 'origin', `HEAD:refs/heads/${current.branch}`], 300_000)
  if (r.code !== 0) return { ...st, state: 'error', message: `Push failed: ${firstLine(r.stderr)}` }
  const sha = (await git(current.folder, ['rev-parse', 'HEAD'])).stdout.trim()
  emit({ type: 'pushed', projectId: current.projectId, sessionId: current.sessionId, sha })
  await git(current.folder, ['fetch', 'origin', current.branch])
  return computeStatus(current)
}

export function commitAll(projectId: string, message: string): Promise<GitSyncStatus> {
  return serialized(projectId, async () => {
    const current = getLink(projectId)
    if (!current?.branch) throw new Error('The folder is not following a session.')
    if ((await dirtyFiles(current.folder)).length > 0) {
      await gitOk(current.folder, ['add', '-A'])
      await gitOk(current.folder, ['commit', '-m', message || 'Changes for the agent'])
    }
    return pullLocked(projectId)
  })
}

export function pushForMerge(projectId: string): Promise<string> {
  return serialized(projectId, async () => {
    const current = getLink(projectId)
    if (!current?.branch) throw new Error('The folder is not following a session.')
    const target = `${current.branch}-local`
    // A scratch branch only this user writes to: replacing it is safe.
    await gitOk(current.folder, ['push', '--force', 'origin', `HEAD:refs/heads/${target}`], 300_000)
    return target
  })
}

function overwrittenFiles(stderr: string): string[] {
  // "error: Your local changes to the following files would be overwritten by merge:\n\tpath\n…"
  return stderr
    .split('\n')
    .filter((l) => /^\s+\S/.test(l) && !/^\s*(Please|Aborting|hint:)/.test(l))
    .map((l) => l.trim())
}

function firstLine(text: string): string {
  return text.trim().split('\n')[0] ?? ''
}

// ── the poll: push new local commits, notice agent commits ───────────────────
const pollers = new Map<string, { timer: ReturnType<typeof setInterval>; lastFetch: number }>()

function startPolling(projectId: string): void {
  if (pollers.has(projectId)) return
  const entry = { timer: setInterval(() => void tick(projectId), POLL_MS), lastFetch: Date.now() }
  pollers.set(projectId, entry)
}

export function stopPolling(projectId: string): void {
  const entry = pollers.get(projectId)
  if (entry) clearInterval(entry.timer)
  pollers.delete(projectId)
}

const lastEmitted = new Map<string, string>()

async function tick(projectId: string): Promise<void> {
  if ((pending.get(projectId) ?? 0) > 0) return // a user action is running
  await serialized(projectId, async () => {
    const current = getLink(projectId)
    const entry = pollers.get(projectId)
    if (!current?.branch || !entry) return
    if (Date.now() - entry.lastFetch > FETCH_EVERY_MS) {
      entry.lastFetch = Date.now()
      await git(current.folder, ['fetch', 'origin', current.branch], 120_000)
    }
    let st = await computeStatus(current)
    if (st.state === 'pushing') st = await pushLocked(current, st)
    // Agent commits found by the periodic fetch: fast-forward if nothing is in the way.
    if (st.state === 'behind' && st.dirtyFiles.length === 0) {
      const r = await git(current.folder, ['merge', '--ff-only', `origin/${current.branch}`])
      st = r.code === 0 ? await computeStatus(current) : { ...st, state: 'blocked', blockingFiles: overwrittenFiles(r.stderr) }
    }
    const key = JSON.stringify(st)
    if (lastEmitted.get(projectId) !== key) {
      lastEmitted.set(projectId, key)
      emit({ type: 'status', projectId, status: st })
    }
  }).catch((err) => console.warn('[gitsync] poll failed:', err))
}
