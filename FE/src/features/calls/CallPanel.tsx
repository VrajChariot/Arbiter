import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Chip, type ChipTone } from '@/components/ui/chip'
import { endCall } from '@/client/sdk.gen'
import type { StaffCallView } from '@/client/types.gen'
import { useMe } from '@/features/auth/useMe'
import { errorMessage } from '@/lib/api'
import { type StringKey, t } from '@/lib/i18n'
import { CallSummaryCard } from './CallSummaryCard'
import { invalidateTicketCalls, staffCallKeys, ticketCallQuery } from './staffCallQueries'
import { type StaffAudioPhase, useStaffAudio } from './useStaffAudio'

const LANG = 'en'

const AUDIO_CHIP: Record<StaffAudioPhase, { tone: ChipTone; key: StringKey }> = {
  off: { tone: 'neutral', key: 'staffCall.audio.off' },
  connecting: { tone: 'info', key: 'staffCall.audio.connecting' },
  live: { tone: 'ok', key: 'staffCall.audio.on' },
  unavailable: { tone: 'warn', key: 'staffCall.audio.unavailable' },
  lost: { tone: 'danger', key: 'staffCall.audio.lost' },
}

function elapsedLabel(totalSeconds: number): string {
  const hours = Math.floor(totalSeconds / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return hours > 0 ? `${hours}:${pad(minutes)}:${pad(seconds)}` : `${pad(minutes)}:${pad(seconds)}`
}

/**
 * Voice call controls for the ticket's conversation tab. Shown to the call's claimer, and to managers while the
 * call is live. The server returns the live call, or the most recent ended one for 30 minutes.
 */
export function CallPanel({ ticketId }: { ticketId: string }) {
  const me = useMe().data
  const { data: call } = useQuery(ticketCallQuery(ticketId))
  if (!call || !me) return null
  const isClaimer = call.claimed_by_id === me.id
  const live = call.state === 'human'
  if (!isClaimer && !(me.role === 'manager' && live)) return null
  return <CallCard key={call.call_id} ticketId={ticketId} call={call} isClaimer={isClaimer} />
}

function CallCard({ ticketId, call, isClaimer }: { ticketId: string; call: StaffCallView; isClaimer: boolean }) {
  const qc = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const live = call.state === 'human'
  const ended = call.state === 'ended'
  const canTalk = isClaimer && live
  const { phase, muted, start, toggleMute, hangUp } = useStaffAudio({
    ticketId,
    callId: call.call_id,
    enabled: canTalk,
  })

  const origin = Date.parse(call.claimed_at ?? call.started_at)
  const endedAt = call.ended_at ? Date.parse(call.ended_at) : null
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (endedAt !== null) return
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [endedAt])
  const elapsed = Math.max(0, Math.floor(((endedAt ?? now) - origin) / 1000))

  // The ringing card opens the conversation with `talk=1`: start audio, then drop the flag from the URL.
  // start() is idempotent. StrictMode cancels the first run's start on its cleanup pass and reruns this effect, so no one-shot guard.
  useEffect(() => {
    if (!canTalk || searchParams.get('talk') !== '1') return
    void start()
    setSearchParams(
      (prev) => {
        prev.delete('talk')
        return prev
      },
      { replace: true },
    )
  }, [canTalk, searchParams, setSearchParams, start])

  const end = useMutation({
    mutationFn: async () => (await endCall({ path: { call_id: call.call_id }, throwOnError: true })).data,
    onSuccess: (view) => {
      qc.setQueryData(staffCallKeys.ticketCall(ticketId), view)
      invalidateTicketCalls(qc)
    },
    onError: (err: unknown) => toast.error(errorMessage(err, t(LANG, 'error.generic'))),
  })

  const onEnd = () => {
    hangUp()
    end.mutate()
  }

  let status: { tone: ChipTone; label: string }
  if (ended) {
    status = { tone: 'neutral', label: t(LANG, 'staffCall.state.ended') }
  } else if (!isClaimer) {
    status = { tone: 'info', label: t(LANG, 'staffCall.state.live') }
  } else {
    status = { tone: AUDIO_CHIP[phase].tone, label: t(LANG, AUDIO_CHIP[phase].key) }
  }

  const showTalk = canTalk && (phase === 'off' || phase === 'unavailable' || phase === 'lost')
  const showMute = canTalk && (phase === 'connecting' || phase === 'live')

  return (
    <section aria-label={t(LANG, 'staffCall.heading')} className="flex flex-col gap-4">
      <Card className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="t-mono-12uc">{t(LANG, 'staffCall.heading')}</h2>
            <Chip tone={status.tone}>{status.label}</Chip>
          </div>
          <span className="t-mono-32 tabular-nums">{elapsedLabel(elapsed)}</span>
        </div>

        {!isClaimer ? (
          <p className="t-sans-14">
            {t(LANG, 'staffCall.takenBy', { name: call.claimed_by_name ?? t(LANG, 'staffCall.someone') })}
          </p>
        ) : null}

        {showTalk || showMute || live ? (
          <div className="flex flex-wrap gap-2">
            {showTalk ? (
              <Button variant="primary" onClick={() => void start()}>
                {t(LANG, 'staffCall.talk')}
              </Button>
            ) : null}
            {showMute ? (
              <Button variant="secondary" aria-pressed={muted} onClick={toggleMute}>
                {muted ? t(LANG, 'staffCall.unmute') : t(LANG, 'staffCall.mute')}
              </Button>
            ) : null}
            {live ? (
              <button
                type="button"
                onClick={onEnd}
                disabled={end.isPending}
                className="inline-flex min-h-11 items-center justify-center rounded-md bg-destructive px-4 t-sans-14 font-medium text-destructive-foreground disabled:opacity-50"
              >
                {t(LANG, 'staffCall.end')}
              </button>
            ) : null}
          </div>
        ) : null}
      </Card>

      {isClaimer && ended ? <CallSummaryCard callId={call.call_id} /> : null}
    </section>
  )
}
