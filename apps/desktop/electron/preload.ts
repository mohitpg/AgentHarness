import { ipcRenderer, contextBridge } from 'electron'

// --------- Expose some API to the Renderer process ---------
contextBridge.exposeInMainWorld('ipcRenderer', {
  on(...args: Parameters<typeof ipcRenderer.on>) {
    const [channel, listener] = args
    return ipcRenderer.on(channel, (event, ...args) => listener(event, ...args))
  },
  off(...args: Parameters<typeof ipcRenderer.off>) {
    const [channel, ...omit] = args
    return ipcRenderer.off(channel, ...omit)
  },
  send(...args: Parameters<typeof ipcRenderer.send>) {
    const [channel, ...omit] = args
    return ipcRenderer.send(channel, ...omit)
  },
  invoke(...args: Parameters<typeof ipcRenderer.invoke>) {
    const [channel, ...omit] = args
    return ipcRenderer.invoke(channel, ...omit)
  },

  // You can expose other APTs you need here.
  // ...
})

// --------- Expose backend API base URL to Renderer ---------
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
