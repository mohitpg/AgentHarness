import { useEffect, useMemo, useState } from 'react'

import { listModels } from '../lib/api'
import type { ModelInfo, PermissionMode } from '../types'
import Dropdown from './Dropdown'

const MODES: { id: PermissionMode; label: string; hint: string }[] = [
  { id: 'plan', label: 'Plan', hint: 'read-only: investigates and proposes' },
  { id: 'auto', label: 'Auto', hint: 'edits and runs commands in its sandbox; asks before PRs' },
  { id: 'ask', label: 'Ask', hint: 'asks before every change' },
]

export function ModePicker({
  mode,
  onChange,
}: {
  mode: PermissionMode
  onChange: (mode: PermissionMode) => void
}): JSX.Element {
  const current = MODES.find((m) => m.id === mode) ?? MODES[1]
  return (
    <Dropdown
      className="session-control"
      menuClassName="control-menu"
      menuLabel="Permission mode"
      trigger={({ open, toggle }) => (
        <button
          type="button"
          className={`control-chip mode-${current.id}`}
          onClick={toggle}
          aria-expanded={open}
          title={`Permission mode: ${current.hint}`}
        >
          {current.label}
          <span className="chip-caret" aria-hidden>▾</span>
        </button>
      )}
    >
      {({ close }) => (
        <>
          <div className="menu-label">Permission mode</div>
          {MODES.map((m) => (
            <button
              key={m.id}
              type="button"
              role="menuitem"
              className={m.id === mode ? 'active' : undefined}
              onClick={() => {
                close()
                onChange(m.id)
              }}
            >
              {m.label}
              <span className="attach-menu-hint">{m.hint}</span>
            </button>
          ))}
        </>
      )}
    </Dropdown>
  )
}

// One fetch per app run; the list rarely changes.
let modelsPromise: Promise<{ default: string; models: ModelInfo[] }> | null = null

function useModels(): { defaultModel: string; models: ModelInfo[] } {
  const [state, setState] = useState<{ defaultModel: string; models: ModelInfo[] }>({
    defaultModel: '',
    models: [],
  })
  useEffect(() => {
    modelsPromise ??= listModels()
    let live = true
    modelsPromise
      .then((r) => live && setState({ defaultModel: r.default, models: r.models }))
      .catch(() => {
        modelsPromise = null
      })
    return () => {
      live = false
    }
  }, [])
  return state
}

function price(m: ModelInfo): string {
  if (m.prompt_price === 0 && m.completion_price === 0) return 'free'
  return `$${m.prompt_price}/$${m.completion_price} per M`
}

export function ModelPicker({
  model,
  onChange,
}: {
  model: string | null
  onChange: (model: string | null) => void
}): JSX.Element {
  const { defaultModel, models } = useModels()
  const [filter, setFilter] = useState('')
  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    const list = q
      ? models.filter((m) => m.id.toLowerCase().includes(q) || m.name.toLowerCase().includes(q))
      : models
    return list.slice(0, 80)
  }, [models, filter])
  const label = (model ?? defaultModel ?? '').split('/').pop() || 'Model'

  return (
    <Dropdown
      className="session-control"
      menuClassName="control-menu model-menu"
      menuLabel="Model"
      trigger={({ open, toggle }) => (
        <button
          type="button"
          className="control-chip"
          onClick={toggle}
          aria-expanded={open}
          title={`Model: ${model ?? `${defaultModel} (default)`}`}
        >
          {label}
          <span className="chip-caret" aria-hidden>▾</span>
        </button>
      )}
    >
      {({ close }) => (
        <>
          <input
            className="model-filter"
            autoFocus
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Search models…"
            aria-label="Search models"
          />
          <button
            type="button"
            role="menuitem"
            className={model === null ? 'active' : undefined}
            onClick={() => {
              close()
              onChange(null)
            }}
          >
            Default
            <span className="attach-menu-hint">{defaultModel || 'server default'}</span>
          </button>
          <div className="model-list">
            {shown.map((m) => (
              <button
                key={m.id}
                type="button"
                role="menuitem"
                className={m.id === model ? 'active' : undefined}
                onClick={() => {
                  close()
                  onChange(m.id)
                }}
              >
                {m.name}
                <span className="attach-menu-hint">
                  {m.id} · {Math.round(m.context_length / 1000)}k · {price(m)}
                  {m.supports_vision ? ' · vision' : ''}
                </span>
              </button>
            ))}
            {models.length === 0 && <div className="menu-label">Loading models…</div>}
          </div>
        </>
      )}
    </Dropdown>
  )
}
