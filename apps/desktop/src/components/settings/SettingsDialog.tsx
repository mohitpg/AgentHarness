import { useEffect, useState } from 'react'

import type { Project } from '../../types'
import ApiTokensSettings from './ApiTokensSettings'
import ConnectionsSettings from './ConnectionsSettings'
import DefinitionsSettings from './DefinitionsSettings'

type Tab = 'agents' | 'skills' | 'mcp' | 'a2a' | 'tokens'

const TABS: { id: Tab; label: string; hint: string }[] = [
  {
    id: 'agents',
    label: 'Subagents',
    hint:
      'Subagents the agent can hand work to with the task tool. A repository file ' +
      '.agentharness/agents/<name>.md with the same name replaces one defined here.',
  },
  {
    id: 'skills',
    label: 'Skills',
    hint:
      'Instructions the agent loads on demand with the skill tool. A repository file ' +
      '.agentharness/skills/<name>.md with the same name replaces one defined here.',
  },
  {
    id: 'mcp',
    label: 'MCP servers',
    hint:
      'Remote MCP servers (streamable HTTP). Their tools are offered as <server>__<tool>; ' +
      'tools the server doesn\'t mark read-only ask before they run.',
  },
  {
    id: 'a2a',
    label: 'External agents',
    hint:
      'Agents reachable over A2A, offered through the call_agent tool. Each call asks ' +
      'for approval unless a project rule allows it.',
  },
  {
    id: 'tokens',
    label: 'API tokens',
    hint:
      'Personal tokens that let an A2A client use this project as an agent, at ' +
      '<API>/a2a. A token acts as you, in this project only.',
  },
]

interface Props {
  project: Project
  onClose: () => void
}

// Full-window settings for the active project's extensions.
export default function SettingsDialog({ project, onClose }: Props): JSX.Element {
  const [tab, setTab] = useState<Tab>('agents')
  const current = TABS.find((t) => t.id === tab) ?? TABS[0]

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div className="settings-overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="settings-dialog" role="dialog" aria-modal="true" aria-label="Settings">
        <nav className="settings-nav">
          <div className="settings-nav-title">Settings</div>
          <div className="settings-nav-project" title={project.name}>{project.name}</div>
          {TABS.map((t) => (
            <button
              key={t.id}
              className={t.id === tab ? 'active' : undefined}
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </nav>
        <section className="settings-main">
          <header className="settings-head">
            <h2>{current.label}</h2>
            <button className="settings-close" onClick={onClose} aria-label="Close settings">
              ✕
            </button>
          </header>
          <p className="settings-hint">{current.hint}</p>
          {tab === 'agents' && <DefinitionsSettings key="agent" kind="agent" />}
          {tab === 'skills' && <DefinitionsSettings key="skill" kind="skill" />}
          {tab === 'mcp' && <ConnectionsSettings key="mcp" kind="mcp" />}
          {tab === 'a2a' && <ConnectionsSettings key="a2a" kind="a2a" />}
          {tab === 'tokens' && <ApiTokensSettings />}
        </section>
      </div>
    </div>
  )
}
