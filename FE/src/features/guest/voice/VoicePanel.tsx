import { useEffect, useRef } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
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

export function VoicePanel({ lang, items, humanOwned, onSend, onSwitchToChat }: Props) {
  const seen = useRef<Set<string> | null>(null)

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

  const phase: DisplayPhase = onHold ? 'onHold' : call.phase
  return (
    <section aria-label={t(lang, 'voice.title')} className="flex min-h-0 flex-1 flex-col items-center gap-6 p-6">
      <p aria-live="polite" className="t-mono-12uc text-muted-foreground">
        {t(lang, phaseKey[phase])}
      </p>
      {onHold && <p className="t-sans-14 text-center">{t(lang, 'voice.onHoldText')}</p>}

      <div role="img" aria-label={t(lang, 'voice.level')} className="flex h-16 items-end gap-1">
        {Array.from({ length: 24 }, (_, i) => {
          const level = onHold ? 0 : (call.levels[call.levels.length - 24 + i] ?? 0)
          return (
            <span
              key={i}
              className={cn('w-1 rounded-sm bg-foreground transition-[height] duration-75', !active && 'opacity-30')}
              style={{ height: `${Math.max(6, Math.round(level * 100))}%` }}
            />
          )
        })}
      </div>

      <div className="flex min-h-12 w-full max-w-160 flex-col items-center gap-1 text-center">
        <span className="t-mono-12uc text-muted-foreground">{t(lang, 'voice.transcript')}</span>
        <p className="t-sans-14 min-h-6">{call.transcript}</p>
      </div>

      {active ? (
        <Button variant="secondary" onClick={call.endCall}>
          {t(lang, 'voice.end')}
        </Button>
      ) : (
        <Button variant="primary" onClick={() => void call.start()}>
          {t(lang, 'voice.start')}
        </Button>
      )}

      <button type="button" onClick={onSwitchToChat} className="t-sans-12 underline underline-offset-2">
        {t(lang, 'voice.switchToChat')}
      </button>

      {devMode && call.latencyMs !== null && (
        <p className="t-mono-12uc text-muted-foreground">
          {t(lang, 'voice.latency', { ms: String(call.latencyMs) })}
        </p>
      )}
    </section>
  )
}
