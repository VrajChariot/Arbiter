import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState, type RefObject } from 'react'
import { Link, useParams } from 'react-router'

import { getTicket, getTicketConversation } from '@/client/sdk.gen'
import type { ConversationDetail, TicketDetail } from '@/client/types.gen'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { Skeleton } from '@/components/ui/skeleton'
import { ActivityDialog, ActivityRow } from '@/features/board/ActivityDialog'
import { DemoSection, HoldSection, NeedsAttention, NextStep, WhatsHappening } from '@/features/board/CaseSections'
import { useCaseActions } from '@/features/board/caseActions'
import { ManageCase } from '@/features/board/ManageCase'
import { priorityKey, priorityTone, statusKey, statusTone } from '@/features/board/labels'
import { ticketKeys } from '@/features/board/queries'
import { TodoList } from '@/features/board/TodoList'
import { ActionErrors } from '@/features/board/TicketActions'
import { ApiError, errorMessage } from '@/lib/api'
import { t, type Lang, type StringKey } from '@/lib/i18n'
import { useLiveEvents } from '@/lib/live'
import { cn } from '@/lib/utils'
import { AgentContextPanel } from './AgentContextPanel'
import { ConversationPanel } from './ConversationPanel'

/** Staff chrome is English for now, matching the board. */
const LANG: Lang = 'en'

type Tab = 'conversation' | 'case' | 'agent' | 'stay'
type RailTab = Exclude<Tab, 'conversation'>
type Stay = ConversationDetail['stay']

const RAIL_TABS: RailTab[] = ['case', 'agent', 'stay']
const TAB_LABEL: Record<Tab, StringKey> = {
  conversation: 'ticket.tab.conversation',
  case: 'ticket.tab.case',
  agent: 'ticket.tab.agent',
  stay: 'ticket.tab.stay',
}
/** Live events that change what the conversation pane shows. */
const CONVERSATION_EVENTS: Record<string, true> = { message: true, owner: true, 'suggestions.ready': true }

/** One ticket: its case, its guest conversation (when bound) and the agent's context. */
/** Statuses that end a ticket: its chat is read-only and its to-do list is finished. */
const CLOSED = new Set<string>(['resolved', 'resolved_by_agent'])

export function TicketPage() {
  const { ticketId = '' } = useParams()
  const qc = useQueryClient()
  const [showChat, setShowChat] = useState(true)
  const [railTab, setRailTab] = useState<RailTab>('case')
  const [activityOpen, setActivityOpen] = useState(false)
  const activityButton = useRef<HTMLButtonElement>(null)

  const detail = useQuery({
    queryKey: ticketKeys.detail(ticketId),
    queryFn: async () => (await getTicket({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    retry: false,
  })
  const ticket = detail.data
  const conversationId = ticket?.conversation_id ?? null
  const conversation = useQuery({
    queryKey: ticketKeys.conversation(ticketId),
    queryFn: async () =>
      (await getTicketConversation({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    enabled: conversationId !== null,
    retry: false,
  })

  useLiveEvents(
    'staff',
    (event) => {
      if (event.type === 'ticket') void qc.invalidateQueries({ queryKey: ticketKeys.detail(ticketId) })
      if (CONVERSATION_EVENTS[event.type]) {
        void qc.invalidateQueries({ queryKey: ticketKeys.conversation(ticketId) })
      }
    },
    undefined,
    undefined,
    conversationId ? [conversationId] : [],
  )

  if (detail.isError) return <TicketLoadError error={detail.error} onRetry={() => void detail.refetch()} />
  if (!ticket) return <TicketSkeleton />

  const hasChat = conversationId !== null
  const showConversation = hasChat && showChat
  const closeActivity = () => {
    setActivityOpen(false)
    // The dialog takes focus on open; return it to the row that opened it.
    requestAnimationFrame(() => activityButton.current?.focus())
  }

  return (
    <div className="flex flex-col gap-6 px-4 py-6 md:px-8">
      <Link to="/tickets" className="t-sans-14 w-fit text-foreground/70 hover:text-foreground">
        ‹ {t(LANG, 'nav.tickets')}
      </Link>
      <TicketHeader ticket={ticket} guest={conversation.data?.stay.guest.name ?? null} />
      {!hasChat && <p className="t-sans-14 text-foreground/70">{t(LANG, 'ticket.noChat')}</p>}

      <div role="tablist" aria-label={t(LANG, 'ticket.tabs')} className="flex flex-wrap gap-1">
        {hasChat && (
          <TabButton selected={showConversation} onSelect={() => setShowChat(true)}>
            {t(LANG, TAB_LABEL.conversation)}
          </TabButton>
        )}
        {RAIL_TABS.map((tab) => (
          <TabButton
            key={tab}
            selected={!showConversation && railTab === tab}
            onSelect={() => {
              setRailTab(tab)
              setShowChat(false)
            }}
          >
            {t(LANG, TAB_LABEL[tab])}
          </TabButton>
        ))}
      </div>

      <div className={cn('grid gap-6', hasChat && 'lg:grid-cols-[minmax(0,1fr)_400px]')}>
        {hasChat && (
          <div className={cn('min-w-0 flex-col', showConversation ? 'flex' : 'hidden', 'lg:flex')}>
            {conversation.isPending && <Skeleton className="h-96 w-full" />}
            {conversation.isError && (
              <p role="alert" className="t-sans-14">
                {errorMessage(conversation.error, t(LANG, 'ticket.loadError'))}
              </p>
            )}
            {conversation.data && (
              <ConversationPanel
                ticketId={ticketId}
                conversation={conversation.data}
                closed={ticket !== undefined && CLOSED.has(ticket.status)}
              />
            )}
          </div>
        )}

        <div className={cn('min-w-0 flex-col gap-6', showConversation ? 'hidden lg:flex' : 'flex')}>
          {railTab === 'case' && (
            <CaseBody
              ticket={ticket}
              wide={!hasChat}
              onOpenActivity={() => setActivityOpen(true)}
              activityButton={activityButton}
            />
          )}
          {railTab === 'agent' && <AgentContextPanel ticketId={ticketId} />}
          {railTab === 'stay' &&
            (conversation.isPending && hasChat ? (
              <Skeleton className="h-40 w-full" />
            ) : conversation.data ? (
              <StayPanel stay={conversation.data.stay} />
            ) : (
              <p className="t-sans-14 text-foreground/70">{t(LANG, 'ticket.noChat')}</p>
            ))}
        </div>
      </div>

      {activityOpen && <ActivityDialog ticket={ticket} lang={LANG} onClose={closeActivity} />}
    </div>
  )
}

function TicketHeader({ ticket, guest }: { ticket: TicketDetail; guest: string | null }) {
  const { assignment } = ticket
  return (
    <header className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="t-mono-12uc text-foreground/70">ARB-{ticket.number}</span>
        <Chip tone={statusTone[ticket.status]}>{t(LANG, statusKey(ticket.status))}</Chip>
        <Chip tone={priorityTone[ticket.priority]}>{t(LANG, priorityKey(ticket.priority))}</Chip>
      </div>
      <h1 className="t-display-24 text-foreground">{ticket.title}</h1>
      <div className="t-sans-14 flex flex-wrap gap-x-4 gap-y-1 text-foreground/70">
        <span title={assignment.team_reason}>{t(LANG, 'ticket.team', { team: assignment.team_name })}</span>
        {assignment.guest_owner_name && (
          <span title={assignment.guest_owner_reason ?? undefined}>
            {t(LANG, 'ticket.guestOwner', { name: assignment.guest_owner_name })}
          </span>
        )}
        {guest && <span>{t(LANG, 'ticket.guest', { name: guest })}</span>}
      </div>
    </header>
  )
}

function TabButton({
  selected,
  onSelect,
  children,
}: {
  selected: boolean
  onSelect: () => void
  children: string
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={selected}
      onClick={onSelect}
      className={cn(
        't-sans-14 inline-flex h-8 items-center rounded-card px-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        selected ? 'bg-card text-foreground' : 'text-foreground/70',
      )}
    >
      {children}
    </button>
  )
}

function CaseBody({
  ticket,
  wide,
  onOpenActivity,
  activityButton,
}: {
  ticket: TicketDetail
  wide: boolean
  onOpenActivity: () => void
  activityButton: RefObject<HTMLButtonElement | null>
}) {
  const actions = useCaseActions(ticket)
  return (
    <div className="flex flex-col gap-8">
      <NextStep ticket={ticket} lang={LANG} actions={actions} />
      <ActionErrors errors={actions.errors} lang={LANG} />

      <div className={cn('grid gap-8', wide && 'md:grid-cols-[minmax(0,1fr)_320px]')}>
        <div className="flex min-w-0 flex-col gap-8">
          <WhatsHappening ticket={ticket} lang={LANG} />
          {!CLOSED.has(ticket.status) && <TodoList ticket={ticket} lang={LANG} actions={actions} />}
          <NeedsAttention ticket={ticket} lang={LANG} />
        </div>
        <aside className="flex flex-col gap-4">
          <div className="t-sans-14 flex flex-col gap-1 text-foreground/70">
            <p>{ticket.assignment.team_reason}</p>
            {ticket.assignment.guest_owner_reason && <p>{ticket.assignment.guest_owner_reason}</p>}
          </div>
          <ManageCase ticket={ticket} lang={LANG} actions={actions} />
          <HoldSection ticket={ticket} lang={LANG} />
          {!CLOSED.has(ticket.status) && <DemoSection lang={LANG} actions={actions} />}
        </aside>
      </div>

      <ActivityRow ticket={ticket} lang={LANG} onOpen={onOpenActivity} buttonRef={activityButton} />
    </div>
  )
}

function StayPanel({ stay }: { stay: Stay }) {
  return (
    <section aria-label={t(LANG, 'ticket.tab.stay')} className="t-sans-14 flex flex-col gap-3">
      <div className="rounded-card border border-border bg-card p-3">
        <div className="font-medium text-foreground">{stay.guest.name ?? t(LANG, 'ticket.stay.unknownGuest')}</div>
        {stay.guest.email && <div className="text-foreground/70">{stay.guest.email}</div>}
        {stay.guest.phone && <div className="text-foreground/70">{stay.guest.phone}</div>}
      </div>
      {stay.unit ? (
        <div className="rounded-card border border-border bg-card p-3">
          <div className="font-medium text-foreground">{stay.unit.name}</div>
          {stay.unit.address && <div className="text-foreground/70">{stay.unit.address}</div>}
          {stay.unit.access_notes && <div className="text-foreground/70">{stay.unit.access_notes}</div>}
        </div>
      ) : (
        <p className="text-foreground/70">{t(LANG, 'ticket.stay.noUnit')}</p>
      )}
      <div className="text-foreground/70">
        {t(LANG, 'ticket.stay.dates', { from: stay.check_in ?? '—', to: stay.check_out ?? '—' })}
      </div>
    </section>
  )
}

function TicketSkeleton() {
  return (
    <div className="flex flex-col gap-4 px-4 py-6 md:px-8" aria-busy="true" aria-label={t(LANG, 'ticket.loading')}>
      <Skeleton className="h-6 w-40" />
      <Skeleton className="h-8 w-2/3" />
      <Skeleton className="h-96 w-full" />
    </div>
  )
}

function TicketLoadError({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const gone = error instanceof ApiError && (error.status === 403 || error.status === 404)
  return (
    <div role="alert" className="t-sans-14 flex flex-col items-start gap-3 px-4 py-6 md:px-8">
      <p>{gone ? t(LANG, 'ticket.notFound') : errorMessage(error, t(LANG, 'ticket.loadError'))}</p>
      {!gone && (
        <Button variant="secondary" onClick={onRetry}>
          {t(LANG, 'ticket.retry')}
        </Button>
      )}
    </div>
  )
}
