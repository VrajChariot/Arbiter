import { useCallback, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams } from 'react-router'
import { guestMeOptions, guestTicketOptions } from '@/client/@tanstack/react-query.gen'
import { sendGuestTicketMessage, startGuestRequest } from '@/client/sdk.gen'
import type { GuestTurnResult } from '@/client/types.gen'
import { ApiError, isUnauthorized } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { Skeleton } from '@/components/ui/skeleton'
import { browserLang, guestLang, t, type Lang } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { guestStatusKey, guestStatusTone } from './guestStatus'
import { useSessionEnds } from './guestSession'
import { ThreadView } from './ThreadView'

const CROSS_FADE_MS = 200

/**
 * Carried in the router state when a new request opens its ticket (`session`) and when its reply
 * was merged into an open request (`merged`).
 */
type ThreadState = { merged?: boolean; session?: string } | null

/**
 * One route element for `/guest/support/new` and `/guest/support/:ticketId`. A new request that
 * opens a ticket moves to the thread URL with the same `key`, so the page, its chat and any call
 * in progress stay mounted instead of restarting. Every other navigation gets a fresh page.
 */
export function ThreadRoute() {
  const { ticketId } = useParams()
  const location = useLocation()
  const carried = (location.state as ThreadState)?.session
  const key = carried ?? (ticketId ? `t:${ticketId}` : `new:${location.key}`)
  return <ThreadPage key={key} sessionKey={key} ticketId={ticketId} />
}

/**
 * A support thread, or a new request while `ticketId` is undefined. The first reply that opens a
 * ticket cross-fades the header from "New request" to the ticket's title, then replaces the URL
 * with the thread. A reply merged into an open request moves the guest there with a notice.
 */
function ThreadPage({ ticketId, sessionKey }: { ticketId?: string; sessionKey: string }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const location = useLocation()
  const merged = (location.state as ThreadState)?.merged === true
  const me = useQuery({ ...guestMeOptions(), retry: false })
  const lang: Lang = me.data ? guestLang(me.data.language) : browserLang()
  const firstName = me.data?.guest_name.split(' ')[0] ?? ''
  const thread = useQuery({
    ...guestTicketOptions({ path: { ticket_id: ticketId ?? '' } }),
    enabled: ticketId !== undefined,
    retry: false,
  })
  const endSession = useSessionEnds(thread.error)

  const draftRef = useRef<string | undefined>(undefined)
  const queueRef = useRef<Promise<unknown>>(Promise.resolve())
  const boundTicketRef = useRef<string | undefined>(undefined)
  const [draftId, setDraftId] = useState<string | undefined>(undefined)
  const carried = (location.state as ThreadState)?.session
  const [headline, setHeadline] = useState<{ title: string; number: number } | null>(null)

  const send = useCallback(
    async (text: string, channel: 'chat' | 'voice'): Promise<GuestTurnResult> => {
      if (ticketId !== undefined) {
        return (await sendGuestTicketMessage({ path: { ticket_id: ticketId }, body: { text, channel }, throwOnError: true })).data
      }
      // One at a time, so a second turn sent before the first reply doesn't open a second ticket.
      // Once a reply names the ticket, later turns go to it: the server no longer accepts the
      // draft id then, and the URL only follows after the header cross-fade.
      const run = queueRef.current
        .catch(() => undefined)
        .then(async () => {
          const bound = boundTicketRef.current
          if (bound) {
            return (await sendGuestTicketMessage({ path: { ticket_id: bound }, body: { text, channel }, throwOnError: true })).data
          }
          const res = await startGuestRequest({
            body: { text, channel, draft_conversation_id: draftRef.current ?? null },
            throwOnError: true,
          })
          if (!draftRef.current) {
            draftRef.current = res.data.conversation_id
            setDraftId(res.data.conversation_id)
          }
          if (res.data.ticket_id) boundTicketRef.current = res.data.ticket_id
          return res.data
        })
      queueRef.current = run
      return run
    },
    [ticketId],
  )

  const openTicket = useCallback(
    async (id: string) => {
      let next: { title: string; number: number } | null = null
      try {
        const loaded = await queryClient.fetchQuery(guestTicketOptions({ path: { ticket_id: id } }))
        next = { title: loaded.ticket.title, number: loaded.ticket.number }
      } catch {
        next = null
      }
      if (next) {
        setHeadline(next)
        const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
        if (!reducedMotion) {
          await new Promise<void>((resolve) => setTimeout(resolve, CROSS_FADE_MS))
        }
      }
      navigate(`/guest/support/${id}`, { replace: true, state: { session: sessionKey } })
    },
    [navigate, queryClient, sessionKey],
  )

  const onTurn = useCallback(
    (result: GuestTurnResult) => {
      if (!result.ticket_id) return
      if (result.merged) {
        const id = result.ticket_id
        void queryClient
          .fetchQuery(guestTicketOptions({ path: { ticket_id: id } }))
          .catch(() => undefined)
          .then(() => navigate(`/guest/support/${id}`, { replace: true, state: { merged: true, session: sessionKey } }))
        return
      }
      void openTicket(result.ticket_id)
    },
    [navigate, openTicket, queryClient, sessionKey],
  )

  // A request that just opened its ticket keeps this view until the thread has loaded, so a call in progress isn't unmounted by the skeleton.
  if (ticketId === undefined || (thread.isPending && carried !== undefined)) {
    const hasHeadline = headline !== null
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        <header className="flex flex-col gap-2 border-b border-border p-4 sm:p-6">
          <Link
            to="/guest/support"
            className="t-sans-14 self-start rounded-md text-foreground/70 outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            ‹ {t(lang, 'guestportal.nav.support')}
          </Link>
          <h1 className="grid">
            <span
              aria-hidden={hasHeadline || undefined}
              className={cn(
                't-display-20 col-start-1 row-start-1 transition-opacity duration-200 motion-reduce:transition-none',
                hasHeadline ? 'opacity-0' : 'opacity-100',
              )}
            >
              {t(lang, 'guestportal.support.new')}
            </span>
            <span
              className={cn(
                't-display-20 col-start-1 row-start-1 min-w-0 text-balance transition-opacity duration-200 motion-reduce:transition-none',
                hasHeadline ? 'opacity-100' : 'opacity-0',
              )}
            >
              {headline?.title ?? ''}
            </span>
          </h1>
          <span
            className={cn(
              't-mono-12uc text-foreground/70 transition-opacity duration-200 motion-reduce:transition-none',
              hasHeadline ? 'opacity-100' : 'opacity-0',
            )}
          >
            {headline ? `ARB-${headline.number}` : ''}
          </span>
        </header>
        <ThreadView
          lang={lang}
          messages={[]}
          cases={[]}
          conversationId={draftId}
          humanOwned={false}
          greeting={t(lang, 'guestportal.new.greeting', { name: firstName })}
          voiceGreeting={t(lang, 'guestportal.new.greeting', { name: firstName })}
          placeholder={t(lang, 'guestportal.new.placeholder')}
          send={send}
          onTurn={ticketId === undefined ? onTurn : undefined}
          onChanged={() => undefined}
          onUnauthorized={endSession}
        />
      </div>
    )
  }

  if (isUnauthorized(thread.error) || thread.isPending) {
    return (
      <div className="flex flex-col gap-4 p-4 sm:p-6" aria-busy="true">
        <Skeleton className="h-4 w-24" />
        <Skeleton className="h-8 w-3/4" />
        <Skeleton className="h-64 w-full rounded-card" />
      </div>
    )
  }

  if (thread.error instanceof ApiError && thread.error.status === 404) {
    return (
      <div className="flex flex-col gap-4 p-4 sm:p-6">
        <p role="alert" className="t-sans-14">
          {t(lang, 'guestportal.thread.notFound')}
        </p>
        <Link to="/guest/support" className="t-sans-14 underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
          {t(lang, 'guestportal.nav.support')}
        </Link>
      </div>
    )
  }

  if (thread.isError || !thread.data) {
    return (
      <div className="flex flex-col gap-4 p-4 sm:p-6">
        <p role="alert" className="t-sans-14">
          {t(lang, 'guestportal.thread.error')}
        </p>
        <Button variant="secondary" onClick={() => void thread.refetch()}>
          {t(lang, 'tryAgain')}
        </Button>
      </div>
    )
  }

  const data = thread.data
  const closed = data.ticket.status === 'resolved'

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex flex-col gap-2 border-b border-border p-4 sm:p-6">
        <Link
          to="/guest/support"
          className="t-sans-14 self-start rounded-md text-foreground/70 outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          ‹ {t(lang, 'guestportal.nav.support')}
        </Link>
        <div className="flex items-start justify-between gap-3">
          <h1 className="t-display-20 min-w-0 text-balance">{data.ticket.title}</h1>
          <Chip tone={guestStatusTone[data.ticket.status]} className="shrink-0">
            {t(lang, guestStatusKey[data.ticket.status])}
          </Chip>
        </div>
        <span className="t-mono-12uc text-foreground/70">ARB-{data.ticket.number}</span>
      </header>
      <ThreadView
        lang={lang}
        messages={data.messages}
        cases={data.cases ?? []}
        ticketId={data.ticket.id}
        conversationId={data.conversation_id}
        humanOwned={data.owner === 'human'}
        call={data.call ?? null}
        closed={closed}
        voiceGreeting={t(lang, 'guestportal.thread.voiceGreeting', { name: firstName, title: data.ticket.title })}
        notice={merged ? t(lang, 'guestportal.thread.merged', { id: `ARB-${data.ticket.number}` }) : undefined}
        send={send}
        onChanged={() => void thread.refetch()}
        onUnauthorized={endSession}
      />
    </div>
  )
}
