import { useCallback, useEffect, useState } from 'react'

import { API_BASE, createApiToken, listApiTokens, revokeApiToken } from '../../lib/api'
import type { ApiToken, ApiTokenCreated } from '../../types'

function day(iso: string | null): string {
  return iso ? new Date(iso).toLocaleDateString() : 'never'
}

// Personal API tokens for this project's /a2a endpoint.
export default function ApiTokensSettings(): JSX.Element {
  const [tokens, setTokens] = useState<ApiToken[] | null>(null)
  const [name, setName] = useState('')
  const [days, setDays] = useState('90')
  // The token just created: shown once, until the page closes.
  const [created, setCreated] = useState<ApiTokenCreated | null>(null)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback((): void => {
    listApiTokens()
      .then(setTokens)
      .catch((e: Error) => setError(e.message))
  }, [])

  useEffect(load, [load])

  const create = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      const token = await createApiToken(name.trim(), days ? Number(days) : null)
      setCreated(token)
      setCopied(false)
      setName('')
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not create the token')
    } finally {
      setBusy(false)
    }
  }

  const revoke = async (token: ApiToken): Promise<void> => {
    if (!window.confirm(`Revoke "${token.name}"? Clients using it stop working at once.`)) return
    try {
      await revokeApiToken(token.id)
      if (created?.id === token.id) setCreated(null)
      load()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not revoke it')
    }
  }

  const copy = async (): Promise<void> => {
    if (!created) return
    try {
      await navigator.clipboard.writeText(created.token)
      setCopied(true)
    } catch {
      setError('Copy failed; select the token and copy it by hand.')
    }
  }

  return (
    <div className="settings-section">
      <div className="settings-note">
        Agent card: <code>{API_BASE}/a2a/.well-known/agent-card.json</code>. Clients send
        <code> Authorization: Bearer &lt;token&gt;</code> to <code>{API_BASE}/a2a</code>.
      </div>

      {created && (
        <div className="settings-secret">
          <div>Copy this token now. It won't be shown again.</div>
          <div className="settings-secret-row">
            <code>{created.token}</code>
            <button onClick={() => void copy()}>{copied ? 'Copied' : 'Copy'}</button>
          </div>
        </div>
      )}

      {tokens?.length === 0 && <div className="settings-empty">No tokens yet.</div>}
      <ul className="settings-list">
        {tokens?.map((t) => (
          <li key={t.id}>
            <div className="settings-item-main">
              <span className="settings-item-name">{t.name}</span>
              <span className="settings-item-meta mono">{t.prefix}…</span>
              <span className="settings-item-meta">
                created {day(t.created_at)} · last used {day(t.last_used_at)} · expires{' '}
                {day(t.expires_at)}
              </span>
            </div>
            <div className="settings-item-actions">
              <button className="danger" onClick={() => void revoke(t)}>Revoke</button>
            </div>
          </li>
        ))}
      </ul>

      <form
        className="settings-form"
        onSubmit={(e) => {
          e.preventDefault()
          void create()
        }}
      >
        <div className="settings-row">
          <label>
            New token name
            <input value={name} onChange={(e) => setName(e.target.value)} required
              placeholder="ci-pipeline" />
          </label>
          <label className="narrow">
            Expires
            <select value={days} onChange={(e) => setDays(e.target.value)}>
              <option value="30">in 30 days</option>
              <option value="90">in 90 days</option>
              <option value="365">in a year</option>
              <option value="">never</option>
            </select>
          </label>
        </div>
        <div className="settings-form-actions">
          <button type="submit" className="primary" disabled={busy || !name.trim()}>
            Create token
          </button>
        </div>
      </form>
      {error && <div className="settings-error">{error}</div>}
    </div>
  )
}
