import { useCallback, useEffect, useState, type ChangeEvent } from 'react'

import {
  createA2AAgent,
  createMcpServer,
  deleteA2AAgent,
  deleteMcpServer,
  listA2AAgents,
  listMcpServers,
  updateA2AAgent,
  updateMcpServer,
} from '../../lib/api'
import type { A2AAgentInput, McpServerInput } from '../../types'

// MCP servers and external A2A agents share a shape: a name, a URL, saved
// headers (write-only) and an on/off switch. MCP servers add a tool
// allow-list, agents a description.
type Kind = 'mcp' | 'a2a'

interface Item {
  id: string
  name: string
  url: string
  header_names: string[]
  enabled: boolean
  description?: string
  tool_allowlist?: string[]
}

type Input = McpServerInput & A2AAgentInput

const API: Record<Kind, {
  list: () => Promise<Item[]>
  create: (input: Input) => Promise<unknown>
  update: (id: string, input: Input) => Promise<unknown>
  remove: (id: string) => Promise<void>
}> = {
  mcp: {
    list: listMcpServers,
    create: createMcpServer,
    update: updateMcpServer,
    remove: deleteMcpServer,
  },
  a2a: {
    list: listA2AAgents,
    create: createA2AAgent,
    update: updateA2AAgent,
    remove: deleteA2AAgent,
  },
}

interface Draft {
  name: string
  url: string
  extra: string // MCP: tool allow-list (comma-separated); A2A: description
  headers: string // "Name: value" per line; empty on edit keeps the saved ones
  clearHeaders: boolean
}

const EMPTY: Draft = { name: '', url: '', extra: '', headers: '', clearHeaders: false }

// "Authorization: Bearer x" lines → {Authorization: "Bearer x"}.
function parseHeaders(text: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const line of text.split('\n')) {
    const at = line.indexOf(':')
    if (at <= 0) continue
    const name = line.slice(0, at).trim()
    if (name) out[name] = line.slice(at + 1).trim()
  }
  return out
}

export default function ConnectionsSettings({ kind }: { kind: Kind }): JSX.Element {
  const api = API[kind]
  const noun = kind === 'mcp' ? 'MCP server' : 'agent'
  const [items, setItems] = useState<Item[] | null>(null)
  const [editing, setEditing] = useState<Item | 'new' | null>(null)
  const [draft, setDraft] = useState<Draft>(EMPTY)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback((): void => {
    api.list()
      .then(setItems)
      .catch((e: Error) => setError(e.message))
  }, [api])

  useEffect(load, [load])

  const open = (item: Item | null): void => {
    setError(null)
    setEditing(item ?? 'new')
    setDraft(item ? {
      name: item.name,
      url: item.url,
      extra: kind === 'mcp' ? (item.tool_allowlist ?? []).join(', ') : item.description ?? '',
      headers: '',
      clearHeaders: false,
    } : EMPTY)
  }

  const save = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    const input: Input = { name: draft.name.trim(), url: draft.url.trim() }
    if (kind === 'mcp') {
      input.tool_allowlist = draft.extra.split(',').map((t) => t.trim()).filter(Boolean)
    } else {
      input.description = draft.extra.trim()
    }
    const headers = parseHeaders(draft.headers)
    if (Object.keys(headers).length > 0) input.headers = headers
    else if (draft.clearHeaders) input.headers = {}
    try {
      if (editing === 'new') await api.create(input)
      else if (editing) await api.update(editing.id, input)
      setEditing(null)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : `Could not save the ${noun}`)
    } finally {
      setBusy(false)
    }
  }

  const toggle = async (item: Item): Promise<void> => {
    try {
      await api.update(item.id, { enabled: !item.enabled })
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not update it')
    }
  }

  const remove = async (item: Item): Promise<void> => {
    if (!window.confirm(`Remove the ${noun} "${item.name}"? Its saved headers are deleted too.`)) {
      return
    }
    try {
      await api.remove(item.id)
      if (editing !== 'new' && editing?.id === item.id) setEditing(null)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not remove it')
    }
  }

  const set = (field: 'name' | 'url' | 'extra' | 'headers') => (
    e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>,
  ): void => setDraft((d) => ({ ...d, [field]: e.target.value }))

  const saved = editing !== null && editing !== 'new' ? editing.header_names : []

  return (
    <div className="settings-section">
      {items === null && !error && <div className="settings-empty">Loading…</div>}
      {items?.length === 0 && editing === null && (
        <div className="settings-empty">No {noun}s in this project yet.</div>
      )}
      <ul className="settings-list">
        {items?.map((item) => (
          <li key={item.id} className={item.enabled ? undefined : 'disabled'}>
            <div className="settings-item-main">
              <span className="settings-item-name">{item.name}</span>
              <span className="settings-item-meta mono">{item.url}</span>
              {item.description && <span className="settings-item-meta">{item.description}</span>}
              <span className="settings-item-meta">
                {item.header_names.length
                  ? `headers: ${item.header_names.join(', ')}`
                  : 'no saved headers'}
                {kind === 'mcp' && ` · tools: ${item.tool_allowlist?.length
                  ? item.tool_allowlist.join(', ') : 'all'}`}
              </span>
            </div>
            <div className="settings-item-actions">
              <label className="settings-switch" title={item.enabled ? 'Enabled' : 'Disabled'}>
                <input type="checkbox" checked={item.enabled} onChange={() => void toggle(item)} />
                on
              </label>
              <button onClick={() => open(item)}>Edit</button>
              <button className="danger" onClick={() => void remove(item)}>Remove</button>
            </div>
          </li>
        ))}
      </ul>

      {editing === null ? (
        <button className="settings-add" onClick={() => open(null)}>Add {noun}</button>
      ) : (
        <form
          className="settings-form"
          onSubmit={(e) => {
            e.preventDefault()
            void save()
          }}
        >
          <div className="settings-row">
            <label className="narrow">
              Name <span className="settings-note">(a-z, 0-9, -)</span>
              <input value={draft.name} onChange={set('name')} required autoFocus
                placeholder={kind === 'mcp' ? 'linear' : 'billing'} />
            </label>
            <label>
              URL
              <input value={draft.url} onChange={set('url')} required type="url"
                placeholder={kind === 'mcp'
                  ? 'https://mcp.example.com/mcp'
                  : 'https://agents.example.com/a2a'} />
            </label>
          </div>
          {kind === 'mcp' ? (
            <label>
              Tools <span className="settings-note">(comma-separated allow-list; empty = all)</span>
              <input value={draft.extra} onChange={set('extra')}
                placeholder="search_issues, get_issue" />
            </label>
          ) : (
            <label>
              Description <span className="settings-note">(what it's for; the agent sees this)</span>
              <input value={draft.extra} onChange={set('extra')} />
            </label>
          )}
          <label>
            Headers <span className="settings-note">(one per line, Name: value; stored
              encrypted and never shown again)</span>
            <textarea value={draft.headers} onChange={set('headers')} rows={3} spellCheck={false}
              placeholder="Authorization: Bearer …" className="mono" />
          </label>
          {saved.length > 0 && (
            <div className="settings-note">
              Saved: {saved.join(', ')}. Leave the box empty to keep them, or enter new ones to
              replace them.{' '}
              <label className="settings-inline">
                <input type="checkbox" checked={draft.clearHeaders}
                  onChange={(e) => setDraft((d) => ({ ...d, clearHeaders: e.target.checked }))} />
                Remove saved headers
              </label>
            </div>
          )}
          <div className="settings-form-actions">
            <button type="submit" className="primary" disabled={busy}>
              {editing === 'new' ? `Add ${noun}` : 'Save'}
            </button>
            <button type="button" onClick={() => setEditing(null)}>Cancel</button>
          </div>
        </form>
      )}
      {error && <div className="settings-error">{error}</div>}
    </div>
  )
}
