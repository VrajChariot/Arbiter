import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState, type KeyboardEvent, type RefObject } from 'react'
import { Link, useParams, useSearchParams } from 'react-router'

import { getTicket, getTicketConversation } from '@/client/sdk.gen'
import type { ConversationDetail, TicketDetail, Widget } from '@/client/types.gen'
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
import { applyCopilotEvent } from '@/features/calls/staffCallQueries'
import { ApiError, errorMessage } from '@/lib/api'
import { t, type Lang, type StringKey } from '@/lib/i18n'
import { useLiveEvents } from '@/lib/live'
import { cn } from '@/lib/utils'
import { AgentContextPanel } from './AgentContextPanel'
import { ConversationPanel } from './ConversationPanel'
import { useUnreadMessages } from './useUnread'

/** Staff chrome is English for now, matching the board. */
const LANG: Lang = 'en'

type Tab = 'overview' | 'conversation' | 'agent' | 'stay'
type Stay = ConversationDetail['stay']

const TAB_LABEL: Record<Tab, StringKey> = {
  overview: 'ticket.tab.case',
  conversation: 'ticket.tab.conversation',
  agent: 'ticket.tab.agent',
  stay: 'ticket.tab.stay',
}
/** Live events that change what the conversation pane shows. */
const CONVERSATION_EVENTS: Record<string, true> = { message: true, owner: true }

/** Statuses that end a ticket: its chat is read-only and its to-do list is finished. */
const CLOSED = new Set<string>(['resolved', 'resolved_by_agent'])

const tabId = (tab: Tab) => `ticket-tab-${tab}`
const panelId = (tab: Tab) => `ticket-panel-${tab}`

export function TicketPage() {
  const { ticketId = '' } = useParams()
  // Keyed so draft, tab and unread state never leak from one ticket to the next.
  return <TicketView key={ticketId} ticketId={ticketId} />
}

function TicketView({ ticketId }: { ticketId: string }) {
  const qc = useQueryClient()
  const [params, setParams] = useSearchParams()
  const [activityOpen, setActivityOpen] = useState(false)
  const activityButton = useRef<HTMLButtonElement>(null)

  const detail = useQuery({
    queryKey: ticketKeys.detail(ticketId),
    queryFn: async () => (await getTicket({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    retry: false,
  })
  const ticket = detail.data
  const conversationId = ticket?.conversation_id ?? null
  const hasChat = conversationId !== null
  const conversation = useQuery({
    queryKey: ticketKeys.conversation(ticketId),
    queryFn: async () =>
      (await getTicketConversation({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    enabled: hasChat,
    retry: false,
  })

  const requested = params.get('tab')
  const tab: Tab =
    requested === 'agent' || requested === 'stay' || (requested === 'conversation' && hasChat)
      ? requested
      : 'overview'
  const unread = useUnreadMessages(ticketId, conversation.data?.messages, tab === 'conversation')

  useLiveEvents(
    'staff',
    (event) => {
      if (event.type === 'ticket') void qc.invalidateQueries({ queryKey: ticketKeys.detail(ticketId) })
      if (CONVERSATION_EVENTS[event.type]) {
        void qc.invalidateQueries({ queryKey: ticketKeys.conversation(ticketId) })
      }
      if (event.type === 'copilot') applyCopilotEvent(qc, ticketId, event.widgets as Widget[])
    },
    undefined,
    undefined,
    conversationId ? [conversationId] : [],
  )

  if (detail.isError) return <TicketLoadError error={detail.error} onRetry={() => void detail.refetch()} />
  if (!ticket) return <TicketSkeleton />

  const tabs: Tab[] = hasChat ? ['overview', 'conversation', 'agent', 'stay'] : ['overview', 'agent', 'stay']
  const selectTab = (next: Tab) => {
    setParams(next === 'overview' ? {} : { tab: next }, { replace: true })
  }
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

      <TabBar tabs={tabs} selected={tab} unread={unread} onSelect={selectTab} />

      <div role="tabpanel" id={panelId('overview')} aria-labelledby={tabId('overview')} hidden={tab !== 'overview'}>
        {tab === 'overview' && (
          <CaseBody ticket={ticket} onOpenActivity={() => setActivityOpen(true)} activityButton={activityButton} />
        )}
      </div>

      {hasChat && (
        // Stays mounted while another tab is open so a half-written reply survives a look at the overview.
        <div
          role="tabpanel"
          id={panelId('conversation')}
          aria-labelledby={tabId('conversation')}
          hidden={tab !== 'conversation'}
        >
          {conversation.isPending && <Skeleton className="mx-auto h-96 w-full max-w-3xl" />}
          {conversation.isError && (
            <p role="alert" className="t-sans-14">
              {errorMessage(conversation.error, t(LANG, 'ticket.loadError'))}
            </p>
          )}
          {conversation.data && (
            <ConversationPanel
              ticketId={ticketId}
              conversation={conversation.data}
              closed={CLOSED.has(ticket.status)}
              active={tab === 'conversation'}
            />
          )}
        </div>
      )}

      {tab === 'agent' && (
        <div role="tabpanel" id={panelId('agent')} aria-labelledby={tabId('agent')} className="max-w-3xl">
          <AgentContextPanel ticketId={ticketId} />
        </div>
      )}
      {tab === 'stay' && (
        <div role="tabpanel" id={panelId('stay')} aria-labelledby={tabId('stay')} className="max-w-3xl">
          {conversation.isPending && hasChat ? (
            <Skeleton className="h-40 w-full" />
          ) : conversation.data ? (
            <StayPanel stay={conversation.data.stay} />
          ) : (
            <p className="t-sans-14 text-foreground/70">{t(LANG, 'ticket.noChat')}</p>
          )}
        </div>
      )}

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

function TabBar({
  tabs,
  selected,
  unread,
  onSelect,
}: {
  tabs: Tab[]
  selected: Tab
  unread: number
  onSelect: (tab: Tab) => void
}) {
  const onKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
    if (step === 0) return
    event.preventDefault()
    const next = tabs[(index + step + tabs.length) % tabs.length]
    onSelect(next)
    document.getElementById(tabId(next))?.focus()
  }
  return (
    <div role="tablist" aria-label={t(LANG, 'ticket.tabs')} className="flex flex-wrap gap-1">
      {tabs.map((tab, index) => {
        const active = tab === selected
        return (
          <button
            key={tab}
            id={tabId(tab)}
            type="button"
            role="tab"
            aria-selected={active}
            aria-controls={panelId(tab)}
            tabIndex={active ? 0 : -1}
            onClick={() => onSelect(tab)}
            onKeyDown={(event) => onKey(event, index)}
            className={cn(
              't-sans-14 inline-flex h-9 items-center gap-2 rounded-card px-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
              active ? 'bg-card text-foreground' : 'text-foreground/70 hover:text-foreground',
            )}
          >
            {t(LANG, TAB_LABEL[tab])}
            {tab === 'conversation' && unread > 0 && (
              <span
                // Re-keyed on every new message so the badge pulses once.
                key={unread}
                className="badge-ping t-sans-12 inline-flex h-5 items-center rounded-full bg-accent px-2 font-medium text-accent-foreground ring-1 ring-inset ring-foreground/20"
              >
                {t(LANG, 'ticket.tab.unread', { count: String(unread) })}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}

function CaseBody({
  ticket,
  onOpenActivity,
  activityButton,
}: {
  ticket: TicketDetail
  onOpenActivity: () => void
  activityButton: RefObject<HTMLButtonElement | null>
}) {
  const actions = useCaseActions(ticket)
  return (
    <div className="flex flex-col gap-8">
      <NextStep ticket={ticket} lang={LANG} actions={actions} />
      <ActionErrors errors={actions.errors} lang={LANG} />

      <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_380px]">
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
