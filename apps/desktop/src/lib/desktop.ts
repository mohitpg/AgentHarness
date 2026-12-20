// The Electron bridge (electron/preload.ts), or null in a plain browser where
// there is no local git and links open in a new tab.

import type { DesktopBridge } from '../../electron/gitsync-types'

export const desktop: DesktopBridge | null = window.desktop ?? null

export function openExternal(url: string): void {
  if (desktop) void desktop.openExternal(url)
  else window.open(url, '_blank', 'noopener')
}
