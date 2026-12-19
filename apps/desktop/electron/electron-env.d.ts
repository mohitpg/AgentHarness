/// <reference types="vite-plugin-electron/electron-env" />

declare namespace NodeJS {
  interface ProcessEnv {
    /**
     * The built directory structure
     *
     * ```tree
     * ├─┬─┬ dist
     * │ │ └── index.html
     * │ │
     * │ ├─┬ dist-electron
     * │ │ ├── main.js
     * │ │ └── preload.js
     * │
     * ```
     */
    APP_ROOT: string
    /** /dist/ or /public/ */
    VITE_PUBLIC: string
  }
}

// The backend URL, defined at build time for the main process (vite.config.ts).
declare const __AGENTHARNESS_API_URL__: string

// Used in Renderer process, expose in `preload.ts`
interface Window {
  ipcRenderer: import('electron').IpcRenderer
  api: { baseUrl: string }
  // Google sign-in bridge (preload → main). Absent in a plain browser, where
  // sign-in isn't possible. `refresh` resolves null once the session is over.
  auth?: {
    login: () => Promise<import('./auth').AuthSession>
    refresh: () => Promise<import('./auth').AuthSession | null>
    logout: () => Promise<void>
  }
}
