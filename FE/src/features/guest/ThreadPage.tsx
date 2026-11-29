import { useCallback } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation, useParams } from 'react-router'
import { guestMeOptions, guestTicketOptions } from '@/client/@tanstack/react-query.gen'
import { sendGuestTicketMessage } from '@/client/sdk.gen'
import { ApiError, isUnauthorized } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { Skeleton } from '@/components/ui/skeleton'
import { browserLang, guestLang, t, type Lang } from '@/lib/i18n'
import { guestStatusKey, guestStatusTone } from './guestStatus'
import { useSessionEnds } from './guestSession'
import { ThreadView } from './ThreadView'

/** Set by NewRequestPage when the new message was added to this open request. */
type ThreadState = { merged?: boolean } | null

export function ThreadPage() {
  const { ticketId = '' } = useParams()
  const location = useLocation()
  const merged = (location.state as ThreadState)?.merged === true
  const me = useQuery({ ...guestMeOptions(), retry: false })
  const lang: Lang = me.data ? guestLang(me.data.language) : browserLang()
  const thread = useQuery({ ...guestTicketOptions({ path: { ticket_id: ticketId } }), retry: false })
  const endSession = useSessionEnds(thread.error)

  const send = useCallback(
    async (text: string, channel: 'chat' | 'voice') =>
      (await sendGuestTicketMessage({ path: { ticket_id: ticketId }, body: { text, channel }, throwOnError: true })).data,
    [ticketId],
  )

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
        closed={closed}
        notice={merged ? t(lang, 'guestportal.thread.merged', { id: `ARB-${data.ticket.number}` }) : undefined}
        send={send}
        onChanged={() => void thread.refetch()}
        onUnauthorized={endSession}
      />
    </div>
  )
}
