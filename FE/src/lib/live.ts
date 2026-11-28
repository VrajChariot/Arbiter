import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router'

/** Server pushes are `{type, ...payload}`: `ticket` carries `ticket_id`, guest `message` carries `message`. */
export type LiveEvent = { type: string; data?: Record<string, unknown>; [key: string]: unknown }

const BACKOFF_MS = [1000, 2000, 5000, 10000]

/**
 * Opens the server-push WebSocket for the principal kind and reconnects with backoff.
 * `connected` goes false as soon as the socket drops; show a banner only after a grace period.
 * Close code 4401 means the session is gone: staff go to /login, guests get `onUnauthorized`.
 * `onReconnect` fires on every open after the first, so callers can refetch what the socket missed.
 */
export function useLiveEvents(
  kind: 'staff' | 'guest',
  onEvent?: (event: LiveEvent) => void,
  onUnauthorized?: () => void,
  onReconnect?: () => void,
): { connected: boolean } {
  const navigate = useNavigate()
  const [connected, setConnected] = useState(true)
  const handlers = useRef({ onEvent, onUnauthorized, onReconnect })
  useEffect(() => {
    handlers.current = { onEvent, onUnauthorized, onReconnect }
  })

  useEffect(() => {
    let socket: WebSocket | null = null
    let timer: ReturnType<typeof setTimeout> | undefined
    let attempt = 0
    let stopped = false
    let openedBefore = false

    const open = () => {
      const scheme = location.protocol === 'https:' ? 'wss' : 'ws'
      socket = new WebSocket(`${scheme}://${location.host}/api/ws/${kind}`)
      socket.onopen = () => {
        attempt = 0
        setConnected(true)
        if (openedBefore) handlers.current.onReconnect?.()
        openedBefore = true
      }
      socket.onmessage = (message) => {
        const event = JSON.parse(message.data) as LiveEvent
        if (event.type !== 'ping') handlers.current.onEvent?.(event)
      }
      socket.onclose = (close) => {
        if (stopped) return
        if (close.code === 4401) {
          if (kind === 'staff') {
            const next = encodeURIComponent(location.pathname + location.search)
            navigate(`/login?next=${next}`, { replace: true })
          } else {
            handlers.current.onUnauthorized?.()
          }
          return
        }
        setConnected(false)
        const delay = BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)]
        attempt += 1
        timer = setTimeout(open, delay)
      }
    }

    open()
    return () => {
      stopped = true
      clearTimeout(timer)
      socket?.close()
    }
  }, [kind, navigate])

  return { connected }
}
