import { app, BrowserWindow, ipcMain, net, protocol, shell } from 'electron'
import { fileURLToPath, pathToFileURL } from 'node:url'
import path from 'node:path'

import * as auth from './auth'
import * as gitsync from './gitsync'
import type { AttachPrep } from './gitsync-types'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

// The built directory structure
//
// ├─┬─┬ dist
// │ │ └── index.html
// │ │
// │ ├─┬ dist-electron
// │ │ ├── main.js
// │ │ └── preload.mjs
// │
process.env.APP_ROOT = path.join(__dirname, '..')

// 🚧 Use ['ENV_NAME'] avoid vite:define plugin - Vite@2.x
export const VITE_DEV_SERVER_URL = process.env['VITE_DEV_SERVER_URL']
export const MAIN_DIST = path.join(process.env.APP_ROOT, 'dist-electron')
export const RENDERER_DIST = path.join(process.env.APP_ROOT, 'dist')

process.env.VITE_PUBLIC = VITE_DEV_SERVER_URL ? path.join(process.env.APP_ROOT, 'public') : RENDERER_DIST

// The built renderer is served from app://agentharness instead of file://, so it
// has a real origin: the backend's CORS allows app://agentharness, and absolute
// asset paths (/assets/…) resolve. Must be registered before the app is ready.
const APP_SCHEME = 'app'
const APP_HOST = 'agentharness'
protocol.registerSchemesAsPrivileged([
  { scheme: APP_SCHEME, privileges: { standard: true, secure: true, supportFetchAPI: true } },
])

// Map app://agentharness/<path> onto a file in the renderer build (dist/).
function serveRenderer(request: Request): Promise<Response> | Response {
  const { host, pathname } = new URL(request.url)
  if (host !== APP_HOST) return new Response('Not found', { status: 404 })
  const decoded = decodeURIComponent(pathname)
  const file = path.join(RENDERER_DIST, decoded === '/' ? 'index.html' : decoded)
  // Never serve anything outside dist/ (e.g. app://agentharness/../../secret).
  const inside = path.relative(RENDERER_DIST, file)
  if (inside.startsWith('..') || path.isAbsolute(inside)) {
    return new Response('Forbidden', { status: 403 })
  }
  return net.fetch(pathToFileURL(file).toString())
}

let win: BrowserWindow | null

function createWindow() {
  win = new BrowserWindow({
    icon: path.join(process.env.VITE_PUBLIC, 'electron-vite.svg'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.mjs'),
      // The preload exposes this as window.api.baseUrl.
      additionalArguments: [`--agentharness-api-url=${auth.API_BASE}`],
    },
  })

  // Links (PRs, GitHub pages, the App install flow) open in the system
  // browser, never in a new Electron window.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isWebUrl(url)) void shell.openExternal(url)
    return { action: 'deny' }
  })

  if (VITE_DEV_SERVER_URL) {
    win.loadURL(VITE_DEV_SERVER_URL)
  } else {
    win.loadURL(`${APP_SCHEME}://${APP_HOST}/`)
  }
}

// Quit when all windows are closed, except on macOS. There, it's common
// for applications and their menu bar to stay active until the user quits
// explicitly with Cmd + Q.
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit()
    win = null
  }
})

app.on('activate', () => {
  // On OS X it's common to re-create a window in the app when the
  // dock icon is clicked and there are no other windows open.
  if (BrowserWindow.getAllWindows().length === 0) {
    createWindow()
  }
})

// Google sign-in + session tokens (see ./auth.ts). The refresh token never
// crosses into the renderer; these return only the access token + user.
ipcMain.handle('auth:login', () => auth.login())
ipcMain.handle('auth:refresh', () => auth.refresh())
ipcMain.handle('auth:logout', () => auth.logout())

function isWebUrl(url: string): boolean {
  try {
    return new URL(url).protocol === 'https:'
  } catch {
    return false
  }
}

ipcMain.handle('shell:openExternal', (_e, url: unknown) => {
  if (typeof url !== 'string' || !isWebUrl(url)) throw new Error('Only https links can be opened')
  return shell.openExternal(url)
})

// Git sync with a local clone (see ./gitsync.ts). Every argument is checked:
// the renderer is not trusted to pass well-formed values.
function text(value: unknown, name: string): string {
  if (typeof value !== 'string' || !value || value.length > 500) throw new Error(`bad ${name}`)
  return value
}

ipcMain.handle('gitsync:get', (_e, projectId: unknown) => gitsync.getLink(text(projectId, 'projectId')))
ipcMain.handle('gitsync:link', (_e, projectId: unknown, repo: unknown) =>
  gitsync.link(text(projectId, 'projectId'), text(repo, 'repo')),
)
ipcMain.handle('gitsync:unlink', (_e, projectId: unknown) => gitsync.unlink(text(projectId, 'projectId')))
ipcMain.handle('gitsync:detach', (_e, projectId: unknown) => gitsync.detach(text(projectId, 'projectId')))
ipcMain.handle(
  'gitsync:attach',
  (_e, projectId: unknown, sessionId: unknown, branch: unknown, base: unknown, prep: unknown) => {
    const how: AttachPrep | undefined = prep === 'commit' || prep === 'stash' ? prep : undefined
    const name = text(branch, 'branch')
    if (!name.startsWith('agentharness/')) throw new Error('not a session branch')
    return gitsync.attach(text(projectId, 'projectId'), text(sessionId, 'sessionId'), name, text(base, 'base'), how)
  },
)
ipcMain.handle('gitsync:status', (_e, projectId: unknown) => gitsync.status(text(projectId, 'projectId')))
ipcMain.handle('gitsync:pull', (_e, projectId: unknown) => gitsync.pull(text(projectId, 'projectId')))
ipcMain.handle('gitsync:commitAll', (_e, projectId: unknown, message: unknown) =>
  gitsync.commitAll(text(projectId, 'projectId'), typeof message === 'string' ? message.slice(0, 2000) : ''),
)
ipcMain.handle('gitsync:pushForMerge', (_e, projectId: unknown) =>
  gitsync.pushForMerge(text(projectId, 'projectId')),
)

app.whenReady().then(() => {
  protocol.handle(APP_SCHEME, serveRenderer)
  createWindow()
})
