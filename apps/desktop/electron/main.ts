import { app, BrowserWindow, ipcMain, net, protocol } from 'electron'
import { fileURLToPath, pathToFileURL } from 'node:url'
import path from 'node:path'

import * as auth from './auth'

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

  // Test active push message to Renderer-process.
  win.webContents.on('did-finish-load', () => {
    win?.webContents.send('main-process-message', (new Date).toLocaleString())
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

app.whenReady().then(() => {
  protocol.handle(APP_SCHEME, serveRenderer)
  createWindow()
})
