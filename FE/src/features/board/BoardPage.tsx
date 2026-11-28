import { useMemo, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { listTickets } from '@/client/sdk.gen'
import type { TicketSummary } from '@/client/types.gen'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import { TicketCard } from './TicketCard'
import { TicketDrawer } from './TicketDrawer'
import { COLUMNS, DONE_PREVIEW, groupTickets, type ColumnKey } from './labels'
import { ticketKeys } from './queries'

/** Staff chrome is English for G1; guest-facing text follows the guest's language. */
const LANG: Lang = 'en'

export function BoardPage() {
  const [params, setParams] = useSearchParams()
  const ticketId = params.get('ticket')
  const tickets = useQuery({
    queryKey: ticketKeys.list(),
    queryFn: async () => (await listTickets({ throwOnError: true })).data,
    retry: false,
  })
  const [showAllDone, setShowAllDone] = useState(false)

  const groups = useMemo(() => groupTickets(tickets.data ?? []), [tickets.data])

  const closeDrawer = () =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.delete('ticket')
        return next
      },
      { preventScrollReset: true },
    )

  return (
    <>
      <div inert={ticketId ? true : undefined} className="flex flex-col gap-6">
      <header className="flex items-baseline justify-between gap-4">
        <h1 className="t-display-32">{t(LANG, 'board.title')}</h1>
        {tickets.data && tickets.data.length > 0 && (
          <span className="t-sans-14 text-foreground/70">{tickets.data.length}</span>
        )}
      </header>

      {tickets.isError && !tickets.data && (
        <div className="flex flex-col items-start gap-3">
          <p role="alert" className="t-sans-14">
            {errorMessage(tickets.error, t(LANG, 'error.generic'))}
          </p>
          <Button variant="secondary" onClick={() => void tickets.refetch()}>
            {t(LANG, 'tryAgain')}
          </Button>
        </div>
      )}

      {tickets.isPending && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-3 xl:grid-cols-5" aria-busy="true">
          {COLUMNS.map((c) => (
            <Skeleton key={c.key} className="h-48 w-full" />
          ))}
        </div>
      )}

      {tickets.data && tickets.data.length === 0 && (
        <p className="t-display-20 py-12 text-center text-foreground/70">{t(LANG, 'board.empty')}</p>
      )}

      {tickets.data && tickets.data.length > 0 && (
        <div className="grid grid-cols-1 items-start gap-4 md:grid-cols-3 xl:grid-cols-5">
          {COLUMNS.map((column) => {
            const all = groups[column.key]
            const capped = column.key === 'done' && !showAllDone && all.length > DONE_PREVIEW
            return (
              <Column
                key={column.key}
                columnKey={column.key}
                count={all.length}
                tickets={capped ? all.slice(0, DONE_PREVIEW) : all}
                activeId={ticketId}
                footer={
                  capped ? (
                    <Button variant="secondary" onClick={() => setShowAllDone(true)} className="w-full">
                      {t(LANG, 'board.showAll')}
                    </Button>
                  ) : null
                }
              />
            )
          })}
        </div>
      )}

      </div>
      {ticketId && <TicketDrawer key={ticketId} ticketId={ticketId} lang={LANG} onClose={closeDrawer} />}
    </>
  )
}

function Column({
  columnKey,
  count,
  tickets,
  activeId,
  footer,
}: {
  columnKey: ColumnKey
  count: number
  tickets: TicketSummary[]
  activeId: string | null
  footer: ReactNode
}) {
  return (
    <section aria-labelledby={`col-${columnKey}`} className="flex min-w-0 flex-col gap-3">
      <h2 id={`col-${columnKey}`} className="t-sans-12uc flex items-center justify-between text-foreground/70">
        <span>{t(LANG, `board.column.${columnKey}`)}</span>
        <span>{count}</span>
      </h2>
      {tickets.length === 0 ? (
        <p className="t-sans-14 rounded-card border border-dashed border-border p-4 text-foreground/70">
          {t(LANG, `board.column.empty.${columnKey}`)}
        </p>
      ) : (
        <ul className="flex flex-col gap-3">
          {tickets.map((ticket) => (
            <li key={ticket.id}>
              <TicketCard ticket={ticket} lang={LANG} active={activeId === ticket.id} />
            </li>
          ))}
        </ul>
      )}
      {footer}
    </section>
  )
}
