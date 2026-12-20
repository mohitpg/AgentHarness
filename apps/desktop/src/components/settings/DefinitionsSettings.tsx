import { useCallback, useEffect, useState, type ChangeEvent } from 'react'

import {
  createDefinition,
  deleteDefinition,
  listDefinitions,
  updateDefinition,
} from '../../lib/api'
import type { Definition, DefinitionInput, DefinitionKind } from '../../types'

interface Draft {
  name: string
  description: string
  body: string
  tools: string // comma-separated; empty = every tool
  model: string
  maxTurns: string
}

const EMPTY: Draft = { name: '', description: '', body: '', tools: '', model: '', maxTurns: '' }

function toDraft(d: Definition): Draft {
  return {
    name: d.name,
    description: d.description,
    body: d.body,
    tools: (d.tools ?? []).join(', '),
    model: d.model ?? '',
    maxTurns: d.max_turns ? String(d.max_turns) : '',
  }
}

function toInput(kind: DefinitionKind, draft: Draft): DefinitionInput {
  const input: DefinitionInput = {
    name: draft.name.trim(),
    description: draft.description.trim(),
    body: draft.body,
  }
  if (kind === 'agent') {
    const tools = draft.tools.split(',').map((t) => t.trim()).filter(Boolean)
    input.tools = tools.length ? tools : null
    input.model = draft.model.trim() || null
    input.max_turns = draft.maxTurns.trim() ? Number(draft.maxTurns) : null
  }
  return input
}

// The project's custom subagents or skills: a list, and an editor for one.
export default function DefinitionsSettings({ kind }: { kind: DefinitionKind }): JSX.Element {
  const [items, setItems] = useState<Definition[] | null>(null)
  // null: no editor open; 'new': adding one; otherwise the id being edited.
  const [editing, setEditing] = useState<string | null>(null)
  const [draft, setDraft] = useState<Draft>(EMPTY)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const noun = kind === 'agent' ? 'subagent' : 'skill'

  const load = useCallback((): void => {
    listDefinitions(kind)
      .then(setItems)
      .catch((e: Error) => setError(e.message))
  }, [kind])

  useEffect(load, [load])

  const open = (item: Definition | null): void => {
    setError(null)
    setEditing(item ? item.id : 'new')
    setDraft(item ? toDraft(item) : EMPTY)
  }

  const save = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      const input = toInput(kind, draft)
      if (editing === 'new') await createDefinition({ ...input, kind })
      else if (editing) await updateDefinition(editing, input)
      setEditing(null)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : `Could not save the ${noun}`)
    } finally {
      setBusy(false)
    }
  }

  const toggle = async (item: Definition): Promise<void> => {
    try {
      await updateDefinition(item.id, { enabled: !item.enabled })
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not update it')
    }
  }

  const remove = async (item: Definition): Promise<void> => {
    if (!window.confirm(`Delete the ${noun} "${item.name}"?`)) return
    try {
      await deleteDefinition(item.id)
      if (editing === item.id) setEditing(null)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not delete it')
    }
  }

  const set = (field: keyof Draft) => (
    e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>,
  ): void => setDraft((d) => ({ ...d, [field]: e.target.value }))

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
              <span className="settings-item-meta">{item.description}</span>
              {kind === 'agent' && (
                <span className="settings-item-meta">
                  tools: {item.tools?.join(', ') ?? 'all'}
                  {item.model && ` · ${item.model}`}
                  {item.max_turns && ` · ${item.max_turns} turns`}
                </span>
              )}
            </div>
            <div className="settings-item-actions">
              <label className="settings-switch" title={item.enabled ? 'Enabled' : 'Disabled'}>
                <input type="checkbox" checked={item.enabled} onChange={() => void toggle(item)} />
                on
              </label>
              <button onClick={() => open(item)}>Edit</button>
              <button className="danger" onClick={() => void remove(item)}>Delete</button>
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
          <label>
            Name
            <input value={draft.name} onChange={set('name')} placeholder="release-notes"
              required autoFocus />
          </label>
          <label>
            Description <span className="settings-note">(when to use it; the agent sees this)</span>
            <input value={draft.description} onChange={set('description')} required />
          </label>
          <label>
            {kind === 'agent' ? 'System prompt' : 'Instructions'}
            <textarea value={draft.body} onChange={set('body')} rows={10} required />
          </label>
          {kind === 'agent' && (
            <div className="settings-row">
              <label>
                Tools <span className="settings-note">(comma-separated; empty = all)</span>
                <input value={draft.tools} onChange={set('tools')} placeholder="read, grep, bash" />
              </label>
              <label>
                Model <span className="settings-note">(empty = default)</span>
                <input value={draft.model} onChange={set('model')}
                  placeholder="anthropic/claude-sonnet-4" />
              </label>
              <label className="narrow">
                Max turns
                <input value={draft.maxTurns} onChange={set('maxTurns')} type="number" min={1}
                  max={200} placeholder="25" />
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
