import { useCallback, useEffect, useReducer, useRef, useState } from 'react'

import {
  answerApproval,
  interruptSession,
  openEventStream,
  postMessage,
  type DraftSettings,
} from '../lib/api'
import { applyEvent, emptySession, type SessionView } from '../lib/session'
import type { SessionEvent } from '../types'

export interface UseSession {
  view: SessionView
  // The event stream is open (replayed and tailing).
  connected: boolean
  // A run is active: the agent is working (Stop is available).
  running: boolean
  error: string | null
  send: (content: string, attachmentIds?: string[]) => Promise<void>
  stop: () => Promise<void>
  // Answer a tool call the agent is waiting on.
  approve: (callId: string, decision: 'allow' | 'deny', remember?: boolean) => Promise<void>
}

export interface UseSessionOptions {
  // A draft has a client-generated id but no session yet; it's created by the
  // first message, so there's no stream to open until then.
  isDraft?: boolean
  // Called once the draft's first message has been accepted.
  onPersisted?: () => void
  // Model and permission mode a draft is created with.
  draftSettings?: DraftSettings
}

type Action = { type: 'reset' } | { type: 'event'; event: SessionEvent }

function reducer(state: SessionView, action: Action): SessionView {
  return action.type === 'reset' ? emptySession : applyEvent(state, action.event)
}

const RETRY_MS = 1500

/** Split an SSE buffer into complete `data:` payloads plus the unfinished tail. */
function takeEvents(buffer: string): { events: SessionEvent[]; rest: string } {
  const events: SessionEvent[] = []
  const blocks = buffer.split('\n\n')
  const rest = blocks.pop() ?? ''
  for (const block of blocks) {
    const data = block
      .split('\n')
      .filter((line) => line.startsWith('data: '))
      .map((line) => line.slice(6))
      .join('\n')
    if (!data) continue // keep-alive comment
    try {
      events.push(JSON.parse(data) as SessionEvent)
    } catch {
      /* malformed frame: skip */
    }
  }
  return { events, rest }
}

/**
 * One session's state, folded from its event log. Opens
 * GET /sessions/{id}/events (replay, then live) and reconnects from the last
 * seen `seq`, so closing the app or losing the network never loses events:
 * runs keep going on the server and the stream catches up on reconnect.
 */
export function useSession(sessionId: string | null, opts: UseSessionOptions = {}): UseSession {
  const [view, dispatch] = useReducer(reducer, emptySession)
  const [connected, setConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // Bumped to (re)open the stream, e.g. once a draft's first message lands.
  const [streamKey, setStreamKey] = useState(0)
  const lastSeqRef = useRef(0)
  const isDraftRef = useRef(opts.isDraft ?? false)
  isDraftRef.current = opts.isDraft ?? false
  const onPersistedRef = useRef(opts.onPersisted)
  onPersistedRef.current = opts.onPersisted
  const draftSettingsRef = useRef(opts.draftSettings)
  draftSettingsRef.current = opts.draftSettings

  useEffect(() => {
    dispatch({ type: 'reset' })
    lastSeqRef.current = 0
    setError(null)
  }, [sessionId])

  useEffect(() => {
    if (!sessionId || isDraftRef.current) return
    const controller = new AbortController()
    let retry: ReturnType<typeof setTimeout> | undefined
    let closed = false

    const connect = async (): Promise<void> => {
      try {
        const res = await openEventStream(sessionId, lastSeqRef.current, controller.signal)
        if (res.status === 404) {
          setError('Session not found')
          return
        }
        if (!res.ok || !res.body) throw new Error(`${res.status}`)
        setConnected(true)
        setError(null)
        const reader = res.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''
        for (;;) {
          const { value, done } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const { events, rest } = takeEvents(buffer)
          buffer = rest
          for (const event of events) {
            if (event.seq != null) lastSeqRef.current = Math.max(lastSeqRef.current, event.seq)
            dispatch({ type: 'event', event })
          }
        }
      } catch {
        /* network drop or abort: reconnect below unless closed */
      }
      setConnected(false)
      if (!closed) retry = setTimeout(() => void connect(), RETRY_MS)
    }

    void connect()
    return () => {
      closed = true
      clearTimeout(retry)
      controller.abort()
      setConnected(false)
    }
  }, [sessionId, streamKey])

  const send = useCallback(
    async (content: string, attachmentIds: string[] = []): Promise<void> => {
      if (!sessionId) return
      setError(null)
      try {
        await postMessage(
          sessionId,
          content,
          attachmentIds,
          isDraftRef.current ? draftSettingsRef.current : undefined,
        )
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Failed to send')
        throw err
      }
      if (isDraftRef.current) {
        isDraftRef.current = false
        onPersistedRef.current?.()
        setStreamKey((k) => k + 1) // the session exists now: open its stream
      }
    },
    [sessionId],
  )

  const stop = useCallback(async (): Promise<void> => {
    if (!sessionId) return
    try {
      await interruptSession(sessionId)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to stop')
    }
  }, [sessionId])

  const approve = useCallback(
    async (callId: string, decision: 'allow' | 'deny', remember = false): Promise<void> => {
      if (!sessionId) return
      try {
        await answerApproval(sessionId, callId, decision, remember)
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Failed to answer')
      }
    },
    [sessionId],
  )

  return { view, connected, running: view.running, error, send, stop, approve }
}
