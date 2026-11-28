import { useEffect, useRef, useState } from 'react'
import { MessageSquare, Phone, PhoneOff } from 'lucide-react'
import { toast } from 'sonner'
import { t, type Lang, type StringKey } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import type { ChatItem } from '../messages'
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
  /** Sends a finished guest turn on the voice channel. */
  onSend: (text: string) => void
  /** True while a team member owns the conversation; the guest's latest message is then awaiting them. */
  humanOwned: boolean
  onSwitchToChat: () => void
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
      <div className="call-blob-halo bg-[radial-gradient(circle,#8fb4e8_0%,#ddf299_45%,transparent_70%)]" />
      <div className="call-blob-core">
        <div className="call-blob-part bg-[radial-gradient(circle_at_28%_28%,#ddf299_0%,#ddf299_30%,#ddf29900_62%)]" />
        <div className="call-blob-part bg-[radial-gradient(circle_at_74%_30%,#8fb4e8_0%,#8fb4e8_28%,#8fb4e800_60%)]" />
        <div className="call-blob-part bg-[radial-gradient(circle_at_50%_80%,#e9a893_0%,#e9a893_26%,#e9a89300_58%)]" />
      </div>
    </div>
  )
}

function RoundButton({
  label,
  onClick,
  tone,
  children,
}: {
  label: string
  onClick: () => void
  tone: 'end' | 'quiet'
  children: React.ReactNode
}) {
  return (
    <div className="flex w-24 flex-col items-center gap-2">
      <button
        type="button"
        onClick={onClick}
        aria-label={label}
        className={cn(
          'flex size-16 items-center justify-center rounded-full transition-transform active:scale-95',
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

export function VoicePanel({ lang, items, humanOwned, onSend, onSwitchToChat }: Props) {
  const seen = useRef<Set<string> | null>(null)
  const logRef = useRef<HTMLDivElement>(null)
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [elapsed, setElapsed] = useState(0)

  const call = useVoiceCall({
    lang,
    onTurn: onSend,
    onFailure: () => {
      toast.error(t(lang, 'voice.unavailable'))
      onSwitchToChat()
    },
  })
  const { active, speak } = call
  // On hold: a human owns the conversation and the guest is waiting on them (UX §6.3).
  const lastRole = items[items.length - 1]?.role
  const onHold = active && humanOwned && lastRole === 'guest' && (call.phase === 'listening' || call.phase === 'thinking')
  // Latency is a demo aid only; it shows solely when the URL has ?dev=1, never to guests.
  const devMode = new URLSearchParams(window.location.search).get('dev') === '1'

  // Messages already in the log are never spoken; only ones that arrive after this point are.
  useEffect(() => {
    if (seen.current === null) seen.current = new Set()
    for (const item of items) {
      if (item.role === 'guest' || seen.current.has(item.id)) continue
      seen.current.add(item.id)
      if (active) void speak(item.text)
    }
  }, [items, active, speak])

  // The call clock and the transcript window both restart with each call.
  useEffect(() => {
    if (!active || startedAt === null) return
    const timer = setInterval(() => setElapsed(Math.floor((Date.now() - startedAt) / 1000)), 1000)
    return () => clearInterval(timer)
  }, [active, startedAt])

  const startCall = () => {
    setStartedAt(Date.now())
    setElapsed(0)
    void call.start()
  }

  const turns =
    !active || startedAt === null
      ? []
      : items.filter((i) => (i.role !== 'system') && Date.parse(i.at) >= startedAt - 2000).slice(-VISIBLE_TURNS)

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: 'smooth' })
  }, [turns.length, call.transcript])

  const phase: DisplayPhase = onHold ? 'onHold' : call.phase
  const recent = call.levels.slice(-AMP_FRAMES)
  const amp = phase === 'listening' && recent.length ? Math.min(1, (recent.reduce((a, b) => a + b, 0) / recent.length) * 2.2) : 0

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

      <div className="mt-4 flex items-start justify-center gap-6">
        <RoundButton label={t(lang, 'voice.switchToChat')} tone="quiet" onClick={onSwitchToChat}>
          <MessageSquare className="size-7" aria-hidden="true" />
        </RoundButton>
        <RoundButton label={t(lang, 'voice.end')} tone="end" onClick={call.endCall}>
          <PhoneOff className="size-7" aria-hidden="true" />
        </RoundButton>
      </div>
    </section>
  )
}
