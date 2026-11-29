import { useEffect, useRef, useState } from 'react'
import { MessageSquare, Mic, MicOff, Phone, PhoneOff, UserRound } from 'lucide-react'
import { toast } from 'sonner'
import { requestGuestCallPerson, startGuestCall } from '@/client/sdk.gen'
import type { GuestCallView } from '@/client/types.gen'
import { t, type Lang, type StringKey } from '@/lib/i18n'
import { tabAuthHeaders } from '@/lib/api'
import type { LiveEvent } from '@/lib/live'
import { cn } from '@/lib/utils'
import type { ChatItem } from '../messages'
import { useGuestAudio, type RtcPush } from './useGuestAudio'
import { useVoiceCall, type VoicePhase } from './useVoiceCall'

type DisplayPhase = VoicePhase | 'onHold'

const phaseKey: Record<DisplayPhase, StringKey> = {
  idle: 'voice.phase.idle',
  connecting: 'voice.phase.connecting',
  listening: 'voice.phase.listening',
  thinking: 'voice.phase.thinking',
  speaking: 'voice.phase.speaking',
  onHold: 'voice.phase.onHold',
}

/** Turns shown on the call screen; older ones are already in the chat log. */
const VISIBLE_TURNS = 6
const AMP_FRAMES = 3

type Props = {
  lang: Lang
  /** The conversation log; agent and team-member messages that arrive during a call are spoken. */
  items: ChatItem[]
  /**
   * Only the messages this view sent or received live. The call lists these, not the server history,
   * so an older thread merged in after a new request never shows up as call turns.
   */
  liveItems: ChatItem[]
  /** Sends a finished guest turn on the voice channel. */
  onSend: (text: string) => void
  /** True while a team member owns the conversation; the guest's latest message is then awaiting them. */
  humanOwned: boolean
  /** Spoken once at the start of each call and shown as its first agent turn; never saved as a message. */
  greeting?: string
  onSwitchToChat: () => void
  /** The ticket this call belongs to; intervention is tracked only when set. */
  ticketId?: string
  /** The ticket's live intervention call from the server, or null. */
  call: GuestCallView | null
  /** Hands this thread's live socket events (`rtc`, `call`) to the panel, which owns the audio call. */
  signalRef: React.RefObject<((event: LiveEvent) => void) | null>
}

function clock(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

function Blob({ phase, amp }: { phase: DisplayPhase; amp: number }) {
  return (
    <div
      aria-hidden="true"
      data-phase={phase}
      className="call-blob size-56 shrink-0 sm:size-64"
      style={{ '--amp': amp.toFixed(3) } as React.CSSProperties}
    >
      <div className="call-blob-halo bg-[radial-gradient(circle,var(--color-signal-info)_0%,var(--color-brand)_45%,transparent_70%)]" />
      <div className="call-blob-core">
        <div className="call-blob-part bg-[radial-gradient(circle_at_28%_28%,var(--color-brand)_0%,var(--color-brand)_30%,transparent_62%)]" />
        <div className="call-blob-part bg-[radial-gradient(circle_at_74%_30%,var(--color-signal-info)_0%,var(--color-signal-info)_28%,transparent_60%)]" />
        <div className="call-blob-part bg-[radial-gradient(circle_at_50%_80%,var(--color-signal-danger)_0%,var(--color-signal-danger)_26%,transparent_58%)]" />
      </div>
    </div>
  )
}

function RoundButton({
  label,
  onClick,
  disabled = false,
  pressed,
  tone,
  children,
}: {
  label: string
  onClick: () => void
  disabled?: boolean
  pressed?: boolean
  tone: 'end' | 'quiet'
  children: React.ReactNode
}) {
  return (
    <div className="flex w-[4.5rem] flex-col items-center gap-2 text-center">
      <button
        type="button"
        onClick={onClick}
        disabled={disabled}
        aria-label={label}
        aria-pressed={pressed}
        className={cn(
          'flex size-16 items-center justify-center rounded-full transition-transform active:scale-95 disabled:opacity-50',
          tone === 'end' && 'bg-destructive text-destructive-foreground',
          tone === 'quiet' && 'bg-background-button-secondary text-text-default',
        )}
      >
        {children}
      </button>
      <span className="t-sans-12 text-muted-foreground">{label}</span>
    </div>
  )
}

export function VoicePanel({ lang, items, liveItems, humanOwned, greeting, ticketId, call: serverCall, onSend, onSwitchToChat, signalRef }: Props) {
  const seen = useRef<Set<string> | null>(null)
  const logRef = useRef<HTMLDivElement>(null)
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [elapsed, setElapsed] = useState(0)
  const [liveCall, setLiveCall] = useState<GuestCallView | null>(serverCall)
  const [asking, setAsking] = useState(false)
  // Set when the specialist ends the call; shown as a notice on the idle screen, not as an error.
  const [endedByStaff, setEndedByStaff] = useState(false)
  // Read by the unmount and pagehide handlers, which must see the latest call without re-binding.
  const liveCallRef = useRef<GuestCallView | null>(serverCall)
  useEffect(() => {
    liveCallRef.current = liveCall
  })
  // Adopt the server's call whenever the prop changes. Done during render, not in an effect.
  const [syncedCall, setSyncedCall] = useState(serverCall)
  if (serverCall !== syncedCall) {
    setSyncedCall(serverCall)
    setLiveCall(serverCall)
  }

  const call = useVoiceCall({
    lang,
    onTurn: onSend,
    onFailure: () => {
      toast.error(t(lang, 'voice.unavailable'))
      onSwitchToChat()
    },
  })
  const audio = useGuestAudio({ micStream: call.micStream })
  const { active, speak } = call
  // On hold: a human owns the conversation and the guest is waiting on them (UX §6.3).
  const lastRole = items[items.length - 1]?.role
  const onHold = active && humanOwned && lastRole === 'guest' && (call.phase === 'listening' || call.phase === 'thinking')
  // Latency is a demo aid only; it shows solely when the URL has ?dev=1, never to guests.
  const devMode = new URLSearchParams(window.location.search).get('dev') === '1'

  // Only messages this view receives live are spoken. Server history (a thread merged in after a new
  // request, a refetch) is never read aloud. Spoken messages are the specialist's own voice, already heard.
  useEffect(() => {
    if (seen.current === null) seen.current = new Set()
    for (const item of liveItems) {
      if (item.role === 'guest' || seen.current.has(item.id)) continue
      seen.current.add(item.id)
      if (active && !item.spoken) void speak(item.text)
    }
  }, [liveItems, active, speak])

  // The specialist's audio call and the call's end arrive via ThreadView's live socket.
  useEffect(() => {
    signalRef.current = (event) => {
      if (event.type === 'rtc') {
        audio.handleSignal(event as unknown as RtcPush)
      } else if (event.type === 'call' && event.state === 'ended' && event.call_id === liveCallRef.current?.id) {
        // The specialist ended the call: close quietly and say so, rather than report an error.
        liveCallRef.current = null
        setLiveCall(null)
        audio.hangUp()
        call.endCall()
        setEndedByStaff(true)
      }
    }
  })

  // The call clock and the transcript window both restart with each call.
  useEffect(() => {
    if (!active || startedAt === null) return
    const timer = setInterval(() => setElapsed(Math.floor((Date.now() - startedAt) / 1000)), 1000)
    return () => clearInterval(timer)
  }, [active, startedAt])

  // Server timestamps come from the app clock, which differs from the browser's in demo mode, so the
  // call's own turns are the messages that weren't there when it started, not those after a time.
  const [beforeCall, setBeforeCall] = useState<ReadonlySet<string>>(new Set())
  const [greeted, setGreeted] = useState<string | null>(null)
  const startCall = () => {
    setBeforeCall(new Set(liveItems.map((i) => i.id)))
    setStartedAt(Date.now())
    setElapsed(0)
    setEndedByStaff(false)
    setGreeted(greeting ?? null)
    void call.start(greeting)
  }

  // Intervention tracking starts once the call has a ticket: at once on a thread, or when a new
  // request's first message opens one. Best effort: the voice call runs even if this fails.
  const trackedFor = useRef<string | null>(null)
  useEffect(() => {
    if (!active) {
      trackedFor.current = null
      return
    }
    if (!ticketId || trackedFor.current === ticketId) return
    trackedFor.current = ticketId
    void startGuestCall({ path: { ticket_id: ticketId }, throwOnError: true })
      .then((res) => setLiveCall(res.data))
      .catch(() => setLiveCall(null))
  }, [active, ticketId])

  const askForPerson = async () => {
    const id = liveCall?.id
    if (!id) return
    setAsking(true)
    try {
      setLiveCall((await requestGuestCallPerson({ path: { call_id: id }, throwOnError: true })).data)
    } catch {
      toast.error(t(lang, 'error.generic'))
    } finally {
      setAsking(false)
    }
  }

  // Tells the server the intervention call is over. keepalive lets the request outlive a closing tab.
  const endServerCall = () => {
    const id = liveCallRef.current?.id
    if (!id) return
    liveCallRef.current = null
    setLiveCall(null)
    void fetch(`/api/guest/calls/${id}/end`, {
      method: 'POST',
      keepalive: true,
      credentials: 'same-origin',
      headers: tabAuthHeaders(),
    })
  }

  const endCall = () => {
    // The server end below already tells the specialist's side, so the audio call closes silently.
    audio.hangUp()
    endServerCall()
    call.endCall()
  }

  // Leaving the page or closing the tab ends the intervention call too.
  // StrictMode mounts, unmounts and remounts in dev; the end waits a tick so the remount can cancel it.
  const pendingEnd = useRef<number | null>(null)
  useEffect(() => {
    if (pendingEnd.current !== null) window.clearTimeout(pendingEnd.current)
    window.addEventListener('pagehide', endServerCall)
    return () => {
      window.removeEventListener('pagehide', endServerCall)
      pendingEnd.current = window.setTimeout(endServerCall, 0)
    }
  }, [])

  const turns: ChatItem[] =
    !active || startedAt === null
      ? []
      : [
          ...(greeted ? [{ id: 'call-greeting', role: 'agent' as const, text: greeted, at: new Date(startedAt).toISOString() }] : []),
          ...liveItems.filter((i) => i.role !== 'system' && !beforeCall.has(i.id)),
        ].slice(-VISIBLE_TURNS)

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: 'smooth' })
  }, [turns.length, call.transcript])

  const phase: DisplayPhase = onHold ? 'onHold' : call.phase
  const recent = call.levels.slice(-AMP_FRAMES)
  const amp = phase === 'listening' && recent.length ? Math.min(1, (recent.reduce((a, b) => a + b, 0) / recent.length) * 2.2) : 0

  const statusLine =
    liveCall?.state === 'needs_human'
      ? t(lang, 'voice.call.connecting')
      : liveCall?.state === 'human' && liveCall.person_name
        ? t(lang, 'voice.call.withPerson', { name: liveCall.person_name })
        : null

  if (!active) {
    return (
      <section
        aria-label={t(lang, 'voice.title')}
        className="flex min-h-0 flex-1 flex-col items-center justify-center gap-6 px-4 pb-10 text-center"
      >
        <Blob phase="idle" amp={0} />
        <div className="flex flex-col items-center gap-1">
          <p className="t-display-20">Arbiter</p>
          <p aria-live="polite" className="t-sans-14 text-muted-foreground">
            {t(lang, phaseKey[phase])}
          </p>
          {endedByStaff && (
            <p role="status" className="t-sans-14 text-muted-foreground">
              {t(lang, 'voice.call.endedByStaff')}
            </p>
          )}
        </div>
        <button
          type="button"
          onClick={startCall}
          className="flex min-h-14 w-full max-w-72 items-center justify-center gap-3 rounded-full bg-background-highlight px-8 t-display-18 text-text-static-dark transition-transform active:scale-95"
        >
          <Phone className="size-6" aria-hidden="true" />
          {t(lang, 'voice.start')}
        </button>
        <button type="button" onClick={onSwitchToChat} className="t-sans-14 text-muted-foreground underline underline-offset-2">
          {t(lang, 'voice.switchToChat')}
        </button>
      </section>
    )
  }

  return (
    <section
      aria-label={t(lang, 'voice.title')}
      className="relative flex min-h-0 flex-1 flex-col items-center overflow-hidden px-4 pb-6 pt-6"
    >
      <header className="flex flex-col items-center gap-1 text-center">
        <p className="t-display-20">Arbiter</p>
        <p aria-live="polite" className="t-mono-12uc mt-1 text-muted-foreground">
          {phase !== 'connecting' ? `${clock(elapsed)} ${t(lang, phaseKey[phase])}` : t(lang, phaseKey[phase])}
        </p>
        {statusLine && (
          <p aria-live="polite" className="t-sans-14 text-muted-foreground">
            {statusLine}
          </p>
        )}
        {audio.connected && (
          <p aria-live="polite" className="t-sans-12 text-muted-foreground">
            {t(lang, 'voice.call.onAudio')}
          </p>
        )}
      </header>

      <div className="flex shrink-0 items-center justify-center py-6">
        <Blob phase={phase} amp={amp} />
      </div>

      <div
        ref={logRef}
        role="log"
        aria-label={t(lang, 'voice.transcript')}
        aria-live="off"
        className="flex min-h-0 w-full flex-1 flex-col gap-3 overflow-y-auto pb-2 [mask-image:linear-gradient(to_bottom,transparent,black_28%)] [scrollbar-width:none]"
      >
        <div className="flex-1" />
        {onHold && <p className="t-sans-14 text-center text-muted-foreground">{t(lang, 'voice.onHoldText')}</p>}
        {turns.map((turn) => {
          const tone =
            turn.role === 'guest'
              ? 'self-end rounded-br-md bg-background-secondary text-text-default'
              : turn.role === 'agent'
                ? 'self-start rounded-bl-md bg-background-inverse text-text-inverse'
                : 'self-start rounded-bl-md bg-background-highlight text-text-static-dark'
          return (
            <p
              key={turn.id}
              className={cn('max-w-[75%] rounded-card px-4 py-3 t-sans-14 break-words [overflow-wrap:anywhere]', tone)}
            >
              {turn.text}
            </p>
          )
        })}
        {call.transcript && (
          <p className="max-w-[75%] self-end rounded-card rounded-br-md bg-background-secondary px-4 py-3 t-sans-14 text-muted-foreground">
            {call.transcript}
          </p>
        )}
      </div>

      {devMode && call.latencyMs !== null && (
        <p className="t-mono-12uc mt-2 text-muted-foreground">{t(lang, 'voice.latency', { ms: String(call.latencyMs) })}</p>
      )}

      <p className="t-sans-12 mt-4 text-center text-muted-foreground">{t(lang, 'voice.call.transcribed')}</p>
      <div className="mt-3 flex items-start justify-center gap-2">
        <RoundButton label={t(lang, 'voice.switchToChat')} tone="quiet" onClick={onSwitchToChat}>
          <MessageSquare className="size-7" aria-hidden="true" />
        </RoundButton>
        <RoundButton
          label={t(lang, call.muted ? 'voice.unmute' : 'voice.mute')}
          tone={call.muted ? 'end' : 'quiet'}
          pressed={call.muted}
          onClick={call.toggleMute}
        >
          {call.muted ? <MicOff className="size-7" aria-hidden="true" /> : <Mic className="size-7" aria-hidden="true" />}
        </RoundButton>
        {liveCall?.state === 'agent' && (
          <RoundButton label={t(lang, 'voice.talkToPerson')} tone="quiet" disabled={asking} onClick={() => void askForPerson()}>
            <UserRound className="size-7" aria-hidden="true" />
          </RoundButton>
        )}
        <RoundButton label={t(lang, 'voice.end')} tone="end" onClick={endCall}>
          <PhoneOff className="size-7" aria-hidden="true" />
        </RoundButton>
      </div>
    </section>
  )
}
