import { useMemo, useState, type ReactNode } from 'react'
import { DndContext, PointerSensor, useDroppable, useSensor, useSensors, type DragEndEvent } from '@dnd-kit/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { guestCommsLoad, listStaff, listTickets, updateTicket } from '@/client/sdk.gen'
import type { TicketStatus, TicketSummary } from '@/client/types.gen'
import { useMe } from '@/features/auth/useMe'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { TicketCard } from './TicketCard'
import { COLUMNS, DONE_PREVIEW, groupTickets, type ColumnKey } from './labels'
import { staffKeys, ticketKeys } from './queries'

/** Staff chrome is English for G1; guest-facing text follows the guest's language. */
const LANG: Lang = 'en'

/** Columns a card may be dropped into. Done and Proposed close are reached by confirm / propose only. */
const DROP_TARGET: Partial<Record<ColumnKey, TicketStatus>> = {
  open: 'open',
  in_progress: 'in_progress',
  waiting: 'waiting',
}
const DRAGGABLE: TicketStatus[] = ['open', 'in_progress', 'waiting']

export function BoardPage() {
  const qc = useQueryClient()
  const { data: me } = useMe()
  const isManager = me?.role === 'manager'
  const tickets = useQuery({
    queryKey: ticketKeys.list(),
    queryFn: async () => (await listTickets({ throwOnError: true })).data,
    retry: false,
  })
  const staff = useQuery({
    queryKey: staffKeys.list(),
    queryFn: async () => (await listStaff({ throwOnError: true })).data,
    retry: false,
  })
  const load = useQuery({
    queryKey: ticketKeys.load(),
    queryFn: async () => (await guestCommsLoad({ throwOnError: true })).data,
    enabled: isManager,
    retry: false,
  })
  const [showAllDone, setShowAllDone] = useState(false)
  const [team, setTeam] = useState('')
  const [assignee, setAssignee] = useState('')
  const [guestOwner, setGuestOwner] = useState('')
  const [dropError, setDropError] = useState<string | null>(null)

  const teams = useMemo(
    () => [...new Set((tickets.data ?? []).map((ticket) => ticket.team))].sort(),
    [tickets.data],
  )
  const visible = useMemo(
    () =>
      (tickets.data ?? []).filter(
        (ticket) =>
          (!team || ticket.team === team) &&
          (!assignee || ticket.lead_assignee_id === assignee) &&
          (!guestOwner || ticket.guest_owner_id === guestOwner),
      ),
    [tickets.data, team, assignee, guestOwner],
  )
  const groups = useMemo(() => groupTickets(visible), [visible])

  const move = useMutation({
    mutationFn: async ({ id, status }: { id: string; status: TicketStatus }) =>
      (await updateTicket({ path: { ticket_id: id }, body: { status }, throwOnError: true })).data,
    onMutate: async ({ id, status }) => {
      await qc.cancelQueries({ queryKey: ticketKeys.list() })
      const before = qc.getQueryData<TicketSummary[]>(ticketKeys.list())
      qc.setQueryData<TicketSummary[]>(ticketKeys.list(), (old) =>
        old?.map((ticket) => (ticket.id === id ? { ...ticket, status } : ticket)),
      )
      return { before }
    },
    onError: (error, _vars, context) => {
      if (context?.before) qc.setQueryData(ticketKeys.list(), context.before)
      setDropError(errorMessage(error, t(LANG, 'board.dropFailed')))
    },
    onSettled: () => qc.invalidateQueries({ queryKey: ticketKeys.all }),
  })

  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }))

  const onDragEnd = (event: DragEndEvent) => {
    if (!event.over) return
    const target = event.over.id as ColumnKey
    const ticket = (tickets.data ?? []).find((item) => item.id === String(event.active.id))
    if (!ticket) return
    const status = DROP_TARGET[target]
    if (!status) {
      setDropError(t(LANG, 'board.dropBlocked'))
      return
    }
    if (ticket.status === status) return
    setDropError(null)
    move.mutate({ id: ticket.id, status })
  }

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        <div className="flex flex-col gap-1">
          <div className="flex items-baseline gap-3">
            <h1 className="t-display-32">
              {t(LANG, isManager ? 'tickets.title.all' : 'tickets.title.mine')}
            </h1>
            {tickets.data && tickets.data.length > 0 && (
              <span className="t-sans-14 text-foreground/70">{tickets.data.length}</span>
            )}
          </div>
          {!isManager && <p className="t-sans-14 text-foreground/70">{t(LANG, 'tickets.subtitle.mine')}</p>}
        </div>
        {tickets.data && tickets.data.length > 0 && (
          <div className="flex flex-wrap items-center gap-3">
            {isManager && (
              <label className="t-sans-14 flex items-center gap-2">
                <span className="text-foreground/70">{t(LANG, 'tickets.filter.guestOwner')}</span>
                <select
                  value={guestOwner}
                  onChange={(e) => setGuestOwner(e.target.value)}
                  className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
                >
                  <option value="">{t(LANG, 'board.filter.all')}</option>
                  {(load.data ?? []).map((person) => (
                    <option key={person.user_id} value={person.user_id}>
                      {person.name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="t-sans-14 flex items-center gap-2">
              <span className="text-foreground/70">{t(LANG, 'board.filter.team')}</span>
              <select
                value={team}
                onChange={(e) => setTeam(e.target.value)}
                className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
              >
                <option value="">{t(LANG, 'board.filter.all')}</option>
                {teams.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label className="t-sans-14 flex items-center gap-2">
              <span className="text-foreground/70">{t(LANG, 'board.filter.assignee')}</span>
              <select
                value={assignee}
                onChange={(e) => setAssignee(e.target.value)}
                className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
              >
                <option value="">{t(LANG, 'board.filter.all')}</option>
                {(staff.data ?? []).map((user) => (
                  <option key={user.id} value={user.id}>
                    {user.name}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}
      </header>

      {isManager && (
        <section aria-labelledby="ticket-load" className="flex flex-col gap-3">
          <h2 id="ticket-load" className="t-sans-14 text-foreground/70">
            {t(LANG, 'tickets.load.label')}
          </h2>
          {load.isPending && (
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4" aria-busy="true">
              <Skeleton className="h-24 w-full" />
              <Skeleton className="h-24 w-full" />
              <Skeleton className="h-24 w-full" />
              <Skeleton className="h-24 w-full" />
            </div>
          )}
          {load.isError && !load.data && (
            <p role="alert" className="t-sans-14">
              {errorMessage(load.error, t(LANG, 'error.generic'))}
            </p>
          )}
          {load.data && (
            <ul className="grid grid-cols-2 gap-3 md:grid-cols-4">
              {load.data.map((person) => {
                const pressed = guestOwner === person.user_id
                return (
                  <li key={person.user_id}>
                    <button
                      type="button"
                      aria-pressed={pressed}
                      onClick={() => setGuestOwner((current) => (current === person.user_id ? '' : person.user_id))}
                      className={cn(
                        'flex w-full flex-col gap-2 rounded-card border bg-card p-4 text-left transition-colors',
                        'hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
                        pressed ? 'border-foreground' : 'border-border',
                      )}
                    >
                      <span className="t-display-16 truncate text-foreground">{person.name}</span>
                      <span className="t-mono-32 text-foreground">{person.open_tickets}</span>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </section>
      )}

      {dropError && (
        <p role="alert" className="t-sans-14 rounded-card border border-border bg-card p-3">
          {dropError}
        </p>
      )}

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
        <DndContext sensors={sensors} onDragEnd={onDragEnd}>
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
        </DndContext>
      )}
    </div>
  )
}

function Column({
  columnKey,
  count,
  tickets,
  footer,
}: {
  columnKey: ColumnKey
  count: number
  tickets: TicketSummary[]
  footer: ReactNode
}) {
  const { setNodeRef, isOver } = useDroppable({ id: columnKey })
  return (
    <section
      ref={setNodeRef}
      aria-labelledby={`col-${columnKey}`}
      className={cn(
        'flex min-w-0 flex-col gap-3 rounded-card transition-colors',
        isOver && DROP_TARGET[columnKey] && 'bg-card ring-2 ring-ring',
      )}
    >
      <h2 id={`col-${columnKey}`} className="t-sans-12uc sticky top-0 z-10 flex items-center justify-between bg-background py-2 text-foreground/70">
        <span>{t(LANG, `board.column.${columnKey}`)}</span>
        <span>{count}</span>
      </h2>
      {tickets.length === 0 ? (
        <p className="t-sans-14 text-foreground/70">
          {t(LANG, `board.column.empty.${columnKey}`)}
        </p>
      ) : (
        <ul className="flex flex-col gap-3">
          {tickets.map((ticket) => (
            <li key={ticket.id}>
              <TicketCard ticket={ticket} lang={LANG} draggable={DRAGGABLE.includes(ticket.status)} />
            </li>
          ))}
        </ul>
      )}
      {footer}
    </section>
  )
}
