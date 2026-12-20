import { contextBridge, ipcRenderer, type IpcRendererEvent } from 'electron'

import type { DesktopBridge, GitSyncEvent } from './gitsync-types'

// Only named functions cross into the renderer. Each maps to one IPC channel
// the main process validates; the renderer never gets raw ipcRenderer, so it
// can't call arbitrary channels.

// --------- Backend API base URL ---------
// The main process decides it (electron/auth.ts) and passes it as a launch
// argument, so the renderer and main always talk to the same backend.
const API_URL_ARG = '--agentharness-api-url='
contextBridge.exposeInMainWorld('api', {
  baseUrl:
    process.argv.find((arg) => arg.startsWith(API_URL_ARG))?.slice(API_URL_ARG.length) ??
    'http://localhost:8000',
})

// --------- Google sign-in (flow + refresh token live in the main process) ---------
contextBridge.exposeInMainWorld('auth', {
  login: () => ipcRenderer.invoke('auth:login'),
  refresh: () => ipcRenderer.invoke('auth:refresh'),
  logout: () => ipcRenderer.invoke('auth:logout'),
})

// --------- System browser + git sync with a local clone ---------
const desktop: DesktopBridge = {
  openExternal: (url) => ipcRenderer.invoke('shell:openExternal', url),
  gitsync: {
    get: (projectId) => ipcRenderer.invoke('gitsync:get', projectId),
    link: (projectId, repo) => ipcRenderer.invoke('gitsync:link', projectId, repo),
    unlink: (projectId) => ipcRenderer.invoke('gitsync:unlink', projectId),
    attach: (projectId, sessionId, branch, base, prep) =>
      ipcRenderer.invoke('gitsync:attach', projectId, sessionId, branch, base, prep),
    detach: (projectId) => ipcRenderer.invoke('gitsync:detach', projectId),
    status: (projectId) => ipcRenderer.invoke('gitsync:status', projectId),
    pull: (projectId) => ipcRenderer.invoke('gitsync:pull', projectId),
    commitAll: (projectId, message) => ipcRenderer.invoke('gitsync:commitAll', projectId, message),
    pushForMerge: (projectId) => ipcRenderer.invoke('gitsync:pushForMerge', projectId),
    onEvent: (listener) => {
      const handler = (_event: IpcRendererEvent, payload: GitSyncEvent): void => listener(payload)
      ipcRenderer.on('gitsync:event', handler)
      return () => {
        ipcRenderer.off('gitsync:event', handler)
      }
    },
  },
}
contextBridge.exposeInMainWorld('desktop', desktop)
