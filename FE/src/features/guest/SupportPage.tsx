import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { guestMeOptions, guestTicketsOptions } from '@/client/@tanstack/react-query.gen'
import type { GuestTicket } from '@/client/types.gen'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { Skeleton } from '@/components/ui/skeleton'
import { isUnauthorized } from '@/lib/api'
import { browserLang, formatDate, guestLang, t, type Lang } from '@/lib/i18n'
import { guestStatusKey, guestStatusTone } from './guestStatus'
import { useSessionEnds } from './guestSession'

export function SupportPage() {
  const me = useQuery({ ...guestMeOptions(), retry: false })
  const lang: Lang = me.data ? guestLang(me.data.language) : browserLang()
  const tickets = useQuery({ ...guestTicketsOptions(), retry: false })
  useSessionEnds(tickets.error)
  const [showResolved, setShowResolved] = useState(false)

  if (isUnauthorized(tickets.error) || tickets.isPending) {
    return (
      <div className="flex flex-col gap-6 p-4 sm:p-6" aria-busy="true">
        <Skeleton className="h-10 w-40" />
        <Skeleton className="h-24 w-full rounded-card" />
        <Skeleton className="h-24 w-full rounded-card" />
      </div>
    )
  }

  if (tickets.isError) {
    return (
      <div className="flex flex-col gap-6 p-4 sm:p-6">
        <h1 className="t-display-24">{t(lang, 'guestportal.nav.support')}</h1>
        <p role="alert" className="t-sans-14">
          {t(lang, 'guestportal.support.error')}
        </p>
        <Button variant="secondary" onClick={() => void tickets.refetch()}>
          {t(lang, 'tryAgain')}
        </Button>
      </div>
    )
  }

  const all = tickets.data
  const open = all.filter((ticket) => ticket.status !== 'resolved')
  const resolved = all.filter((ticket) => ticket.status === 'resolved')

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-6 overflow-y-auto p-4 sm:p-6">
      <header className="flex items-center justify-between gap-4">
        <h1 className="t-display-24">{t(lang, 'guestportal.nav.support')}</h1>
        <Link to="/guest/support/new" className="btn btn-primary">
          {t(lang, 'guestportal.support.new')}
        </Link>
      </header>

      {all.length === 0 && <p className="t-sans-14 text-foreground/70">{t(lang, 'guestportal.support.empty')}</p>}

      {open.length > 0 && (
        <ul className="flex flex-col gap-3">
          {open.map((ticket) => (
            <TicketRow key={ticket.id} ticket={ticket} lang={lang} />
          ))}
        </ul>
      )}

      {resolved.length > 0 && (
        <section className="flex flex-col gap-3">
          <button
            type="button"
            aria-expanded={showResolved}
            onClick={() => setShowResolved((v) => !v)}
            className="t-sans-14 self-start rounded-md text-foreground/70 outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {t(lang, 'guestportal.support.resolved', { n: String(resolved.length) })}
          </button>
          {showResolved && (
            <ul className="flex flex-col gap-3">
              {resolved.map((ticket) => (
                <TicketRow key={ticket.id} ticket={ticket} lang={lang} />
              ))}
            </ul>
          )}
        </section>
      )}
    </div>
  )
}

function TicketRow({ ticket, lang }: { ticket: GuestTicket; lang: Lang }) {
  return (
    <li>
      <Link
        to={`/guest/support/${ticket.id}`}
        className="flex flex-col gap-2 rounded-card bg-card p-4 outline-none transition-colors hover:bg-background-secondary focus-visible:ring-2 focus-visible:ring-ring"
      >
        <div className="flex items-start justify-between gap-3">
          <h2 className="t-sans-16 min-w-0 text-balance">{ticket.title}</h2>
          <Chip tone={guestStatusTone[ticket.status]} className="shrink-0">
            {t(lang, guestStatusKey[ticket.status])}
          </Chip>
        </div>
        {ticket.last_message && <p className="t-sans-14 line-clamp-2 text-foreground/70">{ticket.last_message}</p>}
        <div className="t-mono-12uc flex items-center gap-3 text-foreground/70">
          <span>ARB-{ticket.number}</span>
          <time dateTime={ticket.updated_at}>{formatDate(ticket.updated_at, lang)}</time>
        </div>
      </Link>
    </li>
  )
}
