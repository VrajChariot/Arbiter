import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { claimCall, declineCall, listRingingCalls } from '@/client/sdk.gen'
import type { RingingCall, StaffMe } from '@/client/types.gen'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Chip } from '@/components/ui/chip'
import { ticketKeys } from '@/features/board/queries'
import { ApiError } from '@/lib/api'
import { t, type StringKey } from '@/lib/i18n'
import type { LiveEvent } from '@/lib/live'
import { callKeys } from './queries'

/** How long a "took it" line or a conflict notice stays on the card. */
const NOTICE_MS = 3000

const reasonKeys: Record<string, StringKey> = {
  guest_asked: 'call.ring.reason.guest_asked',
  guard_blocked: 'call.ring.reason.guard_blocked',
  agent_error: 'call.ring.reason.agent_error',
  emergency: 'call.ring.reason.emergency',
}

function clock(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

function reasonText(call: RingingCall): string {
  const key = reasonKeys[call.reason]
  return key ? t('en', key) : call.reason
}

/**
 * Overlay for calls that need a person. Never takes focus and never blocks the page.
 * Staff chrome is English (see StaffShell), so every string here is `en`.
 */
export function RingCard({ me, lastEvent }: { me: StaffMe; lastEvent: LiveEvent | null }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const ringing = useQuery({
    queryKey: callKeys.ringing,
    queryFn: async () => (await listRingingCalls({ throwOnError: true })).data,
    retry: false,
  })
  const calls = ringing.data ?? []
  const top = calls[0] ?? null

  // Remembers each card as last seen, so a call that has just left the list can still say who took it.
  const seen = useRef(new Map<string, RingingCall>())
  useEffect(() => {
    for (const call of calls) seen.current.set(call.call_id, call)
  })

  const [taken, setTaken] = useState<{ call: RingingCall; name: string } | null>(null)
  useEffect(() => {
    if (lastEvent?.type !== 'call' || lastEvent.state !== 'human') return
    const name = typeof lastEvent.claimed_by_name === 'string' ? lastEvent.claimed_by_name : null
    const call = seen.current.get(String(lastEvent.call_id))
    if (!call || !name || name === me.name) return
    setTaken({ call, name })
  }, [lastEvent, me.name])
  useEffect(() => {
    if (!taken) return
    const timer = setTimeout(() => setTaken(null), NOTICE_MS)
    return () => clearTimeout(timer)
  }, [taken])

  const shown = taken ? taken.call : top
  const isTaken = taken !== null
  const hasCard = shown !== null

  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!hasCard) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [hasCard])

  const [pending, setPending] = useState<string | null>(null)
  const { refetch } = ringing
  const [notice, setNotice] = useState<string | null>(null)
  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => {
      setNotice(null)
      void refetch()
    }, NOTICE_MS)
    return () => clearTimeout(timer)
  }, [notice, refetch])

  const claim = useCallback(
    async (call: RingingCall) => {
      setPending(call.call_id)
      setNotice(null)
      try {
        const res = await claimCall({ path: { call_id: call.call_id }, throwOnError: true })
        void queryClient.invalidateQueries({ queryKey: callKeys.ringing })
        void queryClient.invalidateQueries({ queryKey: ticketKeys.all })
        navigate(`/tickets/${res.data.ticket_id}?tab=conversation&talk=1`)
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) {
          void refetch()
        } else if (error instanceof ApiError && error.status === 409) {
          setNotice(error.message || t('en', 'error.generic'))
        } else if (error instanceof ApiError && error.status === 403) {
          setNotice(t('en', 'call.ring.forbidden'))
        } else {
          setNotice(t('en', 'error.generic'))
        }
      } finally {
        setPending(null)
      }
    },
    [navigate, queryClient, refetch],
  )

  const decline = async (call: RingingCall) => {
    setPending(call.call_id)
    try {
      await declineCall({ path: { call_id: call.call_id }, throwOnError: true })
    } finally {
      setPending(null)
      void refetch()
    }
  }

  const canClaim = hasCard && !isTaken && pending === null
  useEffect(() => {
    if (!canClaim || !shown) return
    const onKey = (event: KeyboardEvent) => {
      if (event.altKey && event.code === 'KeyA') {
        event.preventDefault()
        void claim(shown)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [canClaim, shown, claim])

  useEffect(() => {
    if (!hasCard) return
    const original = document.title
    document.title = `● ${t('en', 'call.ring.title')} · ${original}`
    return () => {
      document.title = original
    }
  }, [hasCard])

  if (shown === null) return null

  const elapsed = Math.max(0, Math.floor((now - Date.parse(shown.needs_human_at)) / 1000))
  const more = isTaken ? 0 : calls.length - 1

  return (
    <Card
      role="region"
      aria-label={t('en', 'call.ring.label')}
      aria-live="polite"
      className="fixed bottom-4 right-4 z-40 flex w-[min(26rem,calc(100vw-2rem))] flex-col gap-3 p-4"
    >
      <div className="flex items-center justify-between gap-3">
        <p className="t-display-14m">{t('en', 'call.ring.title')}</p>
        <span className="t-mono-12uc text-muted-foreground">{clock(elapsed)}</span>
      </div>
      <div className="flex min-w-0 items-center gap-2">
        {shown.emergency ? (
          <Chip tone="danger">{t('en', 'call.ring.emergency')}</Chip>
        ) : (
          <span aria-hidden="true" className="size-2.5 shrink-0 rounded-full bg-brand" />
        )}
        <p className="t-sans-14 min-w-0 truncate">
          {shown.guest_name} · {shown.unit_name} · {shown.language.toUpperCase()} ·{' '}
          <span className="t-mono-12uc">ARB-{shown.ticket_number}</span>
        </p>
      </div>
      <dl className="t-sans-14 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        <dt className="text-muted-foreground">{t('en', 'call.ring.why')}</dt>
        <dd>{reasonText(shown)}</dd>
        {shown.problem && (
          <>
            <dt className="text-muted-foreground">{t('en', 'call.ring.problem')}</dt>
            <dd>{shown.problem}</dd>
          </>
        )}
        {shown.tried && (
          <>
            <dt className="text-muted-foreground">{t('en', 'call.ring.tried')}</dt>
            <dd>{shown.tried}</dd>
          </>
        )}
        {shown.says_now && (
          <>
            <dt className="text-muted-foreground">{t('en', 'call.ring.saysNow')}</dt>
            <dd className="italic">“{shown.says_now}”</dd>
          </>
        )}
      </dl>
      {taken ? (
        <p role="status" className="t-sans-14">
          {t('en', 'call.ring.taken', { name: taken.name })}
        </p>
      ) : (
        <>
          {notice && (
            <p role="alert" className="t-sans-14">
              {notice}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="primary"
              loading={pending === shown.call_id}
              disabled={pending !== null}
              onClick={() => void claim(shown)}
            >
              {t('en', 'call.ring.take')}
            </Button>
            <Button variant="secondary" disabled={pending !== null} onClick={() => void decline(shown)}>
              {t('en', 'call.ring.notNow')}
            </Button>
            {more > 0 && (
              <span className="t-mono-12uc ml-auto text-muted-foreground">
                {t('en', 'call.ring.more', { n: String(more) })}
              </span>
            )}
          </div>
        </>
      )}
    </Card>
  )
}
