import { useEffect, useRef, type ReactNode, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { Skeleton } from '@/components/ui/skeleton'
import { getTicket } from '@/client/sdk.gen'
import type { TicketDetail } from '@/client/types.gen'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import { exactTime, humanize, relativeTime } from './format'
import { priorityKey, priorityTone, statusKey, statusTone, taskKey, taskTone } from './labels'
import { ticketKeys } from './queries'

type Props = { ticketId: string; lang: Lang; onClose: () => void }

/** Right-hand 480px panel. The URL carries the ticket id; the board stays mounted behind it. */
export function TicketDrawer({ ticketId, lang, onClose }: Props) {
  const detail = useQuery({
    queryKey: ticketKeys.detail(ticketId),
    queryFn: async () => (await getTicket({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    retry: false,
  })
  const titleRef = useRef<HTMLHeadingElement>(null)
  const hasData = detail.data !== undefined

  // Return focus to the opening card when the drawer closes (the board stays mounted).
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null
    return () => opener?.focus()
  }, [])

  // Move focus into the drawer once its content exists.
  useEffect(() => {
    if (hasData) titleRef.current?.focus()
  }, [hasData])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  const ticket = detail.data
  return (
    <>
      <div aria-hidden onClick={onClose} className="fixed inset-0 z-40 bg-foreground/20" />
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="ticket-drawer-title"
        className="fixed inset-y-0 right-0 z-50 flex w-full max-w-[480px] flex-col bg-background shadow-xl"
      >
        <header className="flex items-center justify-between gap-3 border-b border-border px-5 py-4">
          {ticket ? (
            <div className="flex flex-wrap items-center gap-2">
              <span className="t-mono-12uc text-muted-foreground">ARB-{ticket.number}</span>
              <Chip tone={statusTone[ticket.status]}>{t(lang, statusKey(ticket.status))}</Chip>
            </div>
          ) : (
            <span />
          )}
          <Button
            variant="secondary"
            onClick={onClose}
            aria-label={t(lang, 'drawer.close')}
            className="size-10 shrink-0 px-0"
          >
            <X aria-hidden className="size-5" />
          </Button>
        </header>

        <div className="flex-1 overflow-y-auto px-5 py-5">
          {detail.isPending && (
            <div className="flex flex-col gap-3" aria-busy="true">
              <Skeleton className="h-7 w-4/5" />
              <Skeleton className="h-20 w-full" />
              <Skeleton className="h-24 w-full" />
            </div>
          )}

          {detail.isError && (
            <div className="flex flex-col items-start gap-3">
              <p role="alert" className="t-sans-14">
                {errorMessage(detail.error, t(lang, 'error.generic'))}
              </p>
              <Button variant="secondary" onClick={() => void detail.refetch()}>
                {t(lang, 'tryAgain')}
              </Button>
            </div>
          )}

          {ticket && <TicketBody ticket={ticket} lang={lang} titleRef={titleRef} />}
        </div>
      </div>
    </>
  )
}

function TicketBody({
  ticket,
  lang,
  titleRef,
}: {
  ticket: TicketDetail
  lang: Lang
  titleRef: RefObject<HTMLHeadingElement | null>
}) {
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-3">
        <h2 id="ticket-drawer-title" ref={titleRef} tabIndex={-1} className="t-display-24 outline-none">
          {ticket.title}
        </h2>
        <div className="flex flex-wrap gap-1.5">
          <Chip tone={priorityTone[ticket.priority]}>{t(lang, priorityKey(ticket.priority))}</Chip>
          <Chip tone="neutral">{humanize(ticket.team)}</Chip>
        </div>
        {ticket.summary && <p className="t-sans-14 text-muted-foreground">{ticket.summary}</p>}
      </div>

      <Section label={t(lang, 'drawer.what')}>{ticket.what}</Section>
      <Section label={t(lang, 'drawer.why')}>{ticket.why}</Section>
      <Section label={t(lang, 'drawer.owner')}>{ticket.owner_line}</Section>

      <Section label={t(lang, 'drawer.scope')}>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
          <dt className="text-muted-foreground">{t(lang, 'drawer.units')}</dt>
          <dd>{ticket.unit_names.join(', ') || '—'}</dd>
          <dt className="text-muted-foreground">{t(lang, 'drawer.guests')}</dt>
          <dd>{ticket.guest_names.join(', ') || '—'}</dd>
        </dl>
      </Section>

      <Section label={t(lang, 'drawer.tasks')}>
        {ticket.tasks.length === 0 ? (
          <p className="text-muted-foreground">{t(lang, 'drawer.noTasks')}</p>
        ) : (
          <ol className="flex flex-col divide-y divide-border">
            {ticket.tasks.map((task) => (
              <li key={task.id} className="flex flex-col gap-1.5 py-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium">{task.title}</span>
                  <Chip tone={taskTone[task.status]}>{t(lang, taskKey(task.status))}</Chip>
                </div>
                <div className="t-sans-12 flex flex-wrap gap-x-3 gap-y-1 text-muted-foreground">
                  <span>{humanize(task.team)}</span>
                  <span>
                    {t(lang, 'drawer.assignee')}: {task.assignee_name ?? t(lang, 'drawer.unassigned')}
                  </span>
                  {task.due_at && <span>{t(lang, 'drawer.due', { when: exactTime(task.due_at, lang) })}</span>}
                  {task.waiting_on && <span>{t(lang, 'drawer.waitingOn', { who: task.waiting_on })}</span>}
                  {task.blocks_closure && <span>{t(lang, 'drawer.blocksClosure')}</span>}
                </div>
              </li>
            ))}
          </ol>
        )}
      </Section>

      {ticket.resolution_note && <Section label={t(lang, 'drawer.resolution')}>{ticket.resolution_note}</Section>}

      <Section label={t(lang, 'drawer.timeline')}>
        {ticket.events.length === 0 ? (
          <p className="text-muted-foreground">{t(lang, 'drawer.noEvents')}</p>
        ) : (
          <ol className="flex flex-col gap-3">
            {ticket.events.map((event, i) => (
              <li key={`${event.at}-${i}`} className="flex flex-col">
                <span className="t-sans-12 text-muted-foreground">
                  {exactTime(event.at, lang)} · {humanize(event.actor)} · {relativeTime(event.at, lang)}
                </span>
                <span>
                  <span className="font-medium">{humanize(event.kind)}</span>
                  {event.cause && <span> — {event.cause}</span>}
                </span>
              </li>
            ))}
          </ol>
        )}
      </Section>

      <Section label={t(lang, 'drawer.cost')}>
        <p>
          {ticket.llm.calls === 0
            ? t(lang, 'drawer.notMeasured')
            : t(lang, 'drawer.llm', {
                calls: String(ticket.llm.calls),
                input: String(ticket.llm.input_tokens),
                output: String(ticket.llm.output_tokens),
                ms: String(ticket.llm.latency_ms_total),
              })}
        </p>
      </Section>
    </div>
  )
}

function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="t-sans-12uc text-muted-foreground">{label}</h3>
      <div className="t-sans-14">{children}</div>
    </section>
  )
}
