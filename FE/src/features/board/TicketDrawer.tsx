import { useEffect, useRef, useState, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { X } from 'lucide-react'
import { Chip } from '@/components/ui/chip'
import { Skeleton } from '@/components/ui/skeleton'
import { getTicket } from '@/client/sdk.gen'
import type { TicketDetail } from '@/client/types.gen'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import { ActivityDialog, ActivityRow } from './ActivityDialog'
import { DemoSection, HoldSection, NeedsAttention, NextStep, WhatsHappening } from './CaseSections'
import { ManageCase } from './ManageCase'
import { TodoList } from './TodoList'
import { priorityKey, priorityTone, statusKey, statusTone } from './labels'
import { ticketKeys } from './queries'
import { useCaseActions } from './caseActions'
import { ActionErrors } from './TicketActions'

type Props = { ticketId: string; lang: Lang; onClose: () => void }

/** The case as a sheet over the board. The URL carries the ticket id; the board behind it is `inert` (see BoardPage). */
export function TicketDrawer({ ticketId, lang, onClose }: Props) {
  const detail = useQuery({
    queryKey: ticketKeys.detail(ticketId),
    queryFn: async () => (await getTicket({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    retry: false,
  })
  const dialogRef = useRef<HTMLDivElement>(null)
  const activityButton = useRef<HTMLButtonElement>(null)
  const [activityOpen, setActivityOpen] = useState(false)
  const ticket = detail.data

  const closeActivity = () => {
    setActivityOpen(false)
    // The sheet is inert while the dialog is open, which drops focus: put it back on the opener.
    requestAnimationFrame(() => activityButton.current?.focus())
  }

  // Focus the dialog on mount (even while loading); return focus to the opening card on close.
  useEffect(() => {
    dialogRef.current?.focus()
    return () => {
      // The board wrapper is `inert` while the drawer is open, which also drops focus, so the
      // opener cannot be remembered: find its card again once `inert` is gone.
      requestAnimationFrame(() => {
        document.querySelector<HTMLElement>(`[data-ticket-card="${ticketId}"]`)?.focus()
      })
    }
  }, [ticketId])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <>
      <div aria-hidden onClick={onClose} className="fixed inset-0 z-40 bg-foreground/20" />
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        tabIndex={-1}
        aria-labelledby={ticket ? 'ticket-drawer-title' : undefined}
        aria-label={ticket ? undefined : t(lang, 'drawer.loading')}
        inert={activityOpen ? true : undefined}
        className="fixed inset-y-0 right-0 z-50 flex w-full flex-col bg-background shadow-xl outline-none md:max-w-[960px]"
      >
        {ticket ? (
          <CaseBody
            ticket={ticket}
            lang={lang}
            onClose={onClose}
            onOpenActivity={() => setActivityOpen(true)}
            activityButton={activityButton}
          />
        ) : (
          <div className="flex flex-1 flex-col gap-4 p-6">
            <div className="flex justify-end">
              <CloseButton lang={lang} onClose={onClose} />
            </div>
            {detail.isError ? (
              <p role="alert" className="t-sans-14">
                {errorMessage(detail.error, t(lang, 'drawer.loading'))}
              </p>
            ) : (
              <Skeleton className="h-8 w-2/3" />
            )}
          </div>
        )}
      </div>
      {ticket && activityOpen && <ActivityDialog ticket={ticket} lang={lang} onClose={closeActivity} />}
    </>
  )
}

function CloseButton({ lang, onClose }: { lang: Lang; onClose: () => void }) {
  return (
    <button
      type="button"
      onClick={onClose}
      aria-label={t(lang, 'drawer.close')}
      className="shrink-0 rounded-md p-2 text-foreground/70 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
    >
      <X aria-hidden className="size-5" />
    </button>
  )
}

function CaseBody({
  ticket,
  lang,
  onClose,
  onOpenActivity,
  activityButton,
}: {
  ticket: TicketDetail
  lang: Lang
  onClose: () => void
  onOpenActivity: () => void
  activityButton: RefObject<HTMLButtonElement | null>
}) {
  const actions = useCaseActions(ticket)
  return (
    <>
      <header className="flex items-start justify-between gap-4 px-6 py-5 md:px-8">
        <div className="flex min-w-0 flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="t-mono-12uc text-foreground/70">ARB-{ticket.number}</span>
            <Chip tone={statusTone[ticket.status]}>{t(lang, statusKey(ticket.status))}</Chip>
            <Chip tone={priorityTone[ticket.priority]}>{t(lang, priorityKey(ticket.priority))}</Chip>
          </div>
          <h2 id="ticket-drawer-title" className="t-display-24 text-foreground">
            {ticket.title}
          </h2>
        </div>
        <CloseButton lang={lang} onClose={onClose} />
      </header>

      <div className="flex flex-1 flex-col gap-8 overflow-y-auto px-6 pt-1 pb-8 md:px-8">
        <NextStep ticket={ticket} lang={lang} actions={actions} />
        <ActionErrors errors={actions.errors} lang={lang} />

        <div className="grid gap-8 md:grid-cols-[minmax(0,1fr)_320px]">
          <div className="flex min-w-0 flex-col gap-8">
            <WhatsHappening ticket={ticket} lang={lang} />
            <TodoList ticket={ticket} lang={lang} actions={actions} />
            <NeedsAttention ticket={ticket} lang={lang} />
          </div>
          <aside className="flex flex-col gap-4">
            <ManageCase ticket={ticket} lang={lang} actions={actions} />
            <HoldSection ticket={ticket} lang={lang} />
            <DemoSection lang={lang} actions={actions} />
          </aside>
        </div>

        <ActivityRow ticket={ticket} lang={lang} onOpen={onOpenActivity} buttonRef={activityButton} />
      </div>
    </>
  )
}
