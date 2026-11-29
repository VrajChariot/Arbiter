import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router'
import { Button } from '@/components/ui/button'
import type { ChatMessage, GuestCallView, GuestCaseSummary, GuestTurnResult } from '@/client/types.gen'
import { ApiError } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { useLiveEvents, type LiveEvent } from '@/lib/live'
import { Composer } from './Composer'
import { MessageList } from './MessageList'
import { VoicePanel } from './voice/VoicePanel'
import { mergeMessages, newLocalId, type ChatItem } from './messages'

/** After this long without a reply the typing line adds a "taking longer" note. */
const SLOW_MS = 8000

type Props = {
  lang: Lang
  /** Server history for this thread. */
  messages: ChatMessage[]
  cases: GuestCaseSummary[]
  /** The thread's ticket; undefined on a new request that has no ticket yet. */
  ticketId?: string
  /** Conversation to receive live pushes for. */
  conversationId?: string
  humanOwned: boolean
  /** The ticket's live intervention call; null when none is running. */
  call?: GuestCallView | null
  /** A resolved thread replaces the composer with a pointer to a new request. */
  closed?: boolean
  /** Shown as the first agent bubble, e.g. the greeting on a new request. */
  greeting?: string
  /** Spoken and shown at the start of a voice call; not saved as a message. */
  voiceGreeting?: string
  /** System line above the transcript, e.g. "Added to your open request". */
  notice?: string
  /** Composer placeholder override, e.g. "Describe what's wrong" on a new request. */
  placeholder?: string
  send: (text: string, channel: 'chat' | 'voice') => Promise<GuestTurnResult>
  /** Called after each successful send with the turn result. */
  onTurn?: (result: GuestTurnResult) => void
  /** Refetch the server copy: a live message, an ownership change, or a reconnect. */
  onChanged: () => void
  onUnauthorized: () => void
}

/**
 * Chat | Call for one guest thread. Shared by the support thread and the new request page.
 * Owns the optimistic bubbles and the live socket; the page owns the server copy.
 */
export function ThreadView({
  lang,
  messages,
  cases,
  ticketId,
  conversationId,
  humanOwned,
  call = null,
  closed = false,
  greeting,
  voiceGreeting,
  notice,
  placeholder,
  send: sendTurn,
  onTurn,
  onChanged,
  onUnauthorized,
}: Props) {
  // Socket pushes, optimistic guest bubbles, and failed sends. Merged with the server history below.
  const [local, setLocal] = useState<ChatItem[]>([])
  const [liveCases, setLiveCases] = useState<GuestCaseSummary[] | null>(null)
  const [inFlight, setInFlight] = useState(0)
  const [slow, setSlow] = useState(false)
  const [tab, setTab] = useState<'chat' | 'call'>('chat')
  const [greetingAt] = useState(() => new Date().toISOString())
  // The voice panel's handler for rtc and call events; the panel sets it while mounted.
  const voiceSignal = useRef<((event: LiveEvent) => void) | null>(null)

  const handlers = useRef({ sendTurn, onTurn, onChanged, onUnauthorized })
  useEffect(() => {
    handlers.current = { sendTurn, onTurn, onChanged, onUnauthorized }
  })

  const watch = useMemo(() => (conversationId ? [conversationId] : []), [conversationId])

  useLiveEvents(
    'guest',
    (event) => {
      if (event.type === 'cases' && Array.isArray(event.cases)) {
        setLiveCases(event.cases as GuestCaseSummary[])
        return
      }
      // Audio-call signalling and the call's end go to the voice panel, which owns the call.
      if (event.type === 'rtc') {
        voiceSignal.current?.(event)
        return
      }
      if (event.type === 'call') {
        voiceSignal.current?.(event)
        handlers.current.onChanged()
        return
      }
      if (event.type !== 'message') return
      const incoming = event.message as ChatMessage | undefined
      if (!incoming) {
        // A staff-only change (a private note to the agent) carries no message for the guest.
        handlers.current.onChanged()
        return
      }
      setLocal((prev) =>
        mergeMessages(
          // The guest's own optimistic bubble is replaced by the server copy arriving on the socket.
          prev.filter((i) => !(i.local === 'sending' && incoming.role === 'guest' && i.text === incoming.text)),
          [incoming],
        ),
      )
      // A team member joining or replying changes ownership; the page refetches the server copy.
      handlers.current.onChanged()
    },
    () => handlers.current.onUnauthorized(),
    () => {
      setLiveCases(null)
      handlers.current.onChanged()
    },
    watch,
  )

  useEffect(() => {
    if (inFlight === 0) return
    const timer = setTimeout(() => setSlow(true), SLOW_MS)
    return () => clearTimeout(timer)
  }, [inFlight])

  const send = useCallback(async (text: string, tempId?: string, channel: 'chat' | 'voice' = 'chat') => {
    const id = tempId ?? newLocalId()
    setSlow(false)
    setLocal((prev) =>
      mergeMessages(prev, [
        {
          id,
          role: 'guest',
          text,
          at: new Date().toISOString(),
          local: 'sending',
        },
      ]),
    )
    setInFlight((n) => n + 1)
    try {
      const res = await handlers.current.sendTurn(text, channel)
      setLocal((prev) =>
        mergeMessages(
          prev.filter((i) => i.id !== id),
          res.reply ? [res.message, res.reply] : [res.message],
        ),
      )
      setLiveCases(res.cases ?? [])
      handlers.current.onTurn?.(res)
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        handlers.current.onUnauthorized()
        return
      }
      // 409: the thread was resolved meanwhile; the refetch shows the resolved state.
      if (error instanceof ApiError && error.status === 409) handlers.current.onChanged()
      setLocal((prev) => prev.map((i) => (i.id === id ? { ...i, local: 'failed' } : i)))
    } finally {
      setInFlight((n) => n - 1)
    }
  }, [])

  const items = useMemo(() => mergeMessages(messages, local), [messages, local])
  const shown = useMemo<ChatItem[]>(
    () => (greeting ? [{ id: 'greeting', role: 'agent', text: greeting, at: greetingAt }, ...items] : items),
    [greeting, greetingAt, items],
  )
  const pendingTexts = local.filter((i) => i.local === 'sending').map((i) => i.text)
  const shownCases = liveCases ?? cases

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* A resolved request is read-only: no tabs, no call. */}
      {!closed && (
        <div role="tablist" className="flex gap-2 px-4 pt-3">
          <Button
            role="tab"
            aria-selected={tab === 'chat'}
            variant={tab === 'chat' ? 'primary' : 'secondary'}
            onClick={() => setTab('chat')}
          >
            {t(lang, 'guest.tab.chat')}
          </Button>
          <Button
            role="tab"
            aria-selected={tab === 'call'}
            variant={tab === 'call' ? 'primary' : 'secondary'}
            onClick={() => setTab('call')}
          >
            {t(lang, 'guest.tab.call')}
          </Button>
        </div>
      )}
      {(closed || tab === 'chat') && (
        <div className="flex min-h-0 flex-1 flex-col">
          {notice && (
            <p role="status" className="t-sans-14 mx-4 mt-3 rounded-card bg-card px-3 py-2">
              {notice}
            </p>
          )}
          <MessageList
            items={shown}
            cases={shownCases}
            lang={lang}
            ticketId={ticketId}
            typing={inFlight > 0}
            slow={slow && inFlight > 0}
            onRetry={(item) => void send(item.text, item.id)}
          />
          {closed ? (
            <div className="flex flex-col items-start gap-3 border-t border-border p-4">
              <p className="t-sans-14">{t(lang, 'guestportal.thread.resolved')}</p>
              <Link to="/guest/support/new" className="btn btn-secondary">
                {t(lang, 'guestportal.thread.startNew')}
              </Link>
            </div>
          ) : (
            <Composer
              lang={lang}
              pendingTexts={pendingTexts}
              onSend={(text) => void send(text)}
              placeholder={placeholder}
            />
          )}
        </div>
      )}
      {/* Stays mounted while the chat tab is shown, so an open call keeps running. */}
      {!closed && (
        <div className={cn('flex min-h-0 flex-1 flex-col', tab !== 'call' && 'hidden')}>
          <VoicePanel
            lang={lang}
            items={items}
            liveItems={local}
            humanOwned={humanOwned}
            greeting={voiceGreeting}
            ticketId={ticketId}
            call={call}
            onSend={(text) => void send(text, undefined, 'voice')}
            onSwitchToChat={() => setTab('chat')}
            signalRef={voiceSignal}
          />
        </div>
      )}
    </div>
  )
}
