import { useId, useRef, useState, type ReactNode } from 'react'
import { Building2, Clock, Hourglass, UserRound } from 'lucide-react'
import { Link } from 'react-router'
import { Button } from '@/components/ui/button'
import { Popover } from '@/components/ui/popover'
import type { Priority, TicketDetail } from '@/client/types.gen'
import { errorMessage } from '@/lib/api'
import { t, type Lang, type StringKey } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import type { CaseActions } from './caseActions'
import { dueTime, humanize } from './format'
import { COLUMNS, isOpenTask, leadTask, priorityDot, priorityKey, type ColumnKey } from './labels'

const PRIORITIES: Priority[] = ['low', 'medium', 'high', 'urgent']

/** The statuses a person may move a case between by hand. Closing goes through the Next step strip. */
const WORKING: ColumnKey[] = ['open', 'in_progress', 'waiting']

const inputClass = 't-sans-14 rounded-card border border-border bg-background p-2 text-foreground'
const smallButton =
  't-sans-12 inline-flex min-h-10 items-center justify-center rounded-lg bg-background px-3 text-foreground hover:bg-background/70 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:text-foreground/40'

function Control({ label, hint, children }: { label: string; hint: string; children: ReactNode }) {
  const id = useId()
  return (
    <div role="group" aria-labelledby={id} className="flex flex-col gap-2">
      <p id={id} className="t-sans-12 text-foreground/70">
        {label}
      </p>
      {children}
      <p className="t-sans-12 text-foreground/70">{hint}</p>
    </div>
  )
}

function Initials({ name }: { name: string | null }) {
  const letters = (name ?? '')
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0])
    .join('')
    .toUpperCase()
  return (
    <span
      aria-hidden
      className="t-sans-12 flex size-10 shrink-0 items-center justify-center rounded-full bg-background text-foreground"
    >
      {letters || '?'}
    </span>
  )
}

function PriorityControl({ ticket, lang, actions }: { ticket: TicketDetail; lang: Lang; actions: CaseActions }) {
  const [target, setTarget] = useState<Priority | null>(null)
  const [reason, setReason] = useState('')
  const field = useRef<HTMLInputElement>(null)
  const close = () => {
    setTarget(null)
    actions.setPrio.reset()
  }

  return (
    <Control label={t(lang, 'actions.priority')} hint={t(lang, 'manage.priorityHint')}>
      <Popover
        open={target !== null}
        onClose={close}
        label={t(lang, 'actions.priorityReason')}
        anchor={
          <div className="grid grid-cols-4 gap-1 rounded-lg bg-background p-1">
            {PRIORITIES.map((priority) => {
              const current = priority === ticket.priority
              return (
                <button
                  key={priority}
                  type="button"
                  aria-pressed={current}
                  onClick={() => {
                    if (current) return
                    setTarget(priority)
                    setReason('')
                    requestAnimationFrame(() => field.current?.focus())
                  }}
                  className={cn(
                    't-sans-12 flex min-h-10 flex-col items-center justify-center gap-1.5 rounded-md px-1 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none sm:flex-row sm:gap-1.5',
                    current ? 'bg-card text-foreground ring-1 ring-inset ring-foreground/40' : 'text-foreground/70 hover:bg-card/60',
                    target === priority && 'ring-1 ring-inset ring-foreground/40',
                  )}
                >
                  <span aria-hidden className={cn('size-2 shrink-0 rounded-full', priorityDot[priority])} />
                  {t(lang, priorityKey(priority))}
                </button>
              )
            })}
          </div>
        }
      >
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault()
            if (target && reason.trim()) actions.setPrio.mutate({ priority: target, reason: reason.trim() }, { onSuccess: close })
          }}
        >
          <label className="t-sans-14 flex flex-col gap-1.5">
            <span>{t(lang, 'manage.priorityWhy', { priority: target ? t(lang, priorityKey(target)) : '' })}</span>
            <input ref={field} value={reason} onChange={(e) => setReason(e.target.value)} className={inputClass} />
          </label>
          {actions.setPrio.isError && (
            <p role="alert" className="t-sans-12">
              {errorMessage(actions.setPrio.error, t(lang, 'error.generic'))}
            </p>
          )}
          <div className="flex gap-2">
            <Button
              type="submit"
              variant="primary"
              className="disabled:bg-secondary disabled:text-foreground/40"
              disabled={!reason.trim()}
              loading={actions.setPrio.isPending}
            >
              {t(lang, 'manage.save')}
            </Button>
            <Button type="button" variant="secondary" onClick={close}>
              {t(lang, 'next.cancel')}
            </Button>
          </div>
        </form>
      </Popover>
    </Control>
  )
}

function OwnerControl({ ticket, lang, actions }: { ticket: TicketDetail; lang: Lang; actions: CaseActions }) {
  const [open, setOpen] = useState(false)
  const lead = leadTask(ticket.tasks)
  const name = lead?.assignee_name ?? null
  return (
    <Control label={t(lang, 'manage.owner')} hint={t(lang, 'manage.ownerHint')}>
      <Popover
        open={open}
        onClose={() => setOpen(false)}
        label={t(lang, 'manage.reassign')}
        anchor={
          <div className="flex items-center gap-3">
            <Initials name={name} />
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <p className="t-sans-14 truncate text-foreground">{name ?? t(lang, 'drawer.unassigned')}</p>
              <p className="t-sans-12 truncate text-foreground/70">{humanize(lead?.team ?? ticket.team)}</p>
            </div>
            <button
              type="button"
              aria-haspopup="true"
              aria-expanded={open}
              disabled={!lead}
              onClick={() => setOpen(!open)}
              className={smallButton}
            >
              {t(lang, 'manage.reassign')}
            </button>
          </div>
        }
      >
        {actions.candidates.length === 0 ? (
          <p className="t-sans-14">{t(lang, 'actions.noAssignees')}</p>
        ) : (
          <ul className="flex flex-col">
            {actions.candidates.map((user) => (
              <li key={user.id}>
                <button
                  type="button"
                  disabled={actions.busy}
                  onClick={() => actions.assign.mutate(user.id, { onSuccess: () => setOpen(false) })}
                  className="t-sans-14 flex min-h-10 w-full items-center gap-3 rounded-lg px-2 text-left text-foreground hover:bg-card focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                >
                  <Initials name={user.name} />
                  {user.name}
                </button>
              </li>
            ))}
          </ul>
        )}
        {actions.assign.isError && (
          <p role="alert" className="t-sans-12">
            {errorMessage(actions.assign.error, t(lang, 'error.generic'))}
          </p>
        )}
      </Popover>
    </Control>
  )
}

function StatusControl({ ticket, lang, actions }: { ticket: TicketDetail; lang: Lang; actions: CaseActions }) {
  const current = COLUMNS.find((column) => column.statuses.includes(ticket.status))?.key ?? 'open'
  const index = COLUMNS.findIndex((column) => column.key === current)
  const moves = WORKING.includes(current) ? WORKING.filter((key) => key !== current) : []
  const label = (key: ColumnKey) => t(lang, `board.column.${key}` as StringKey)
  return (
    <Control label={t(lang, 'manage.status')} hint={t(lang, 'manage.statusHint')}>
      <ol className="grid grid-cols-5">
        {COLUMNS.map((column, i) => (
          <li
            key={column.key}
            aria-current={i === index ? 'step' : undefined}
            className="relative flex flex-col items-center gap-1.5 text-center"
          >
            {i > 0 && (
              <span
                aria-hidden
                className={cn('absolute top-[5px] right-1/2 h-px w-full', i <= index ? 'bg-foreground' : 'bg-foreground/25')}
              />
            )}
            <span
              aria-hidden
              className={cn(
                'relative size-[11px] rounded-full',
                i < index && 'bg-foreground',
                i === index && 'bg-foreground ring-4 ring-foreground/20',
                i > index && 'bg-card ring-1 ring-inset ring-foreground/40',
              )}
            />
            <span className={cn('t-sans-12 leading-tight', i === index ? 'text-foreground' : 'text-foreground/70')}>
              {label(column.key)}
            </span>
          </li>
        ))}
      </ol>
      {moves.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {moves.map((key) => (
            <button
              key={key}
              type="button"
              disabled={actions.busy}
              onClick={() => actions.setStatus.mutate(COLUMNS.find((c) => c.key === key)!.statuses[0])}
              className={smallButton}
            >
              {t(lang, 'manage.moveTo', { status: label(key) })}
            </button>
          ))}
        </div>
      )}
      {actions.setStatus.isError && (
        <p role="alert" className="t-sans-12">
          {errorMessage(actions.setStatus.error, t(lang, 'error.generic'))}
        </p>
      )}
    </Control>
  )
}

/** Rail card: the levers on a case, each with the effect it has, and the facts that explain the case. */
export function ManageCase({ ticket, lang, actions }: { ticket: TicketDetail; lang: Lang; actions: CaseActions }) {
  const id = useId()
  const lead = leadTask(ticket.tasks)
  const due = ticket.tasks
    .filter((task) => isOpenTask(task) && task.due_at)
    .map((task) => task.due_at as string)
    .sort()[0]
  const facts: { icon: typeof Clock; label: string; text: string }[] = []
  if (due) {
    const when = dueTime(due, lang)
    facts.push({
      icon: Clock,
      label: t(lang, 'manage.dueLabel'),
      text: ticket.overdue ? t(lang, 'manage.overdue', { when }) : t(lang, 'drawer.due', { when }),
    })
  }
  if (lead?.waiting_on) {
    facts.push({
      icon: Hourglass,
      label: t(lang, 'manage.waitingLabel'),
      text: t(lang, 'drawer.waitingOn', { who: lead.waiting_on }),
    })
  }
  if (ticket.unit_names.length > 0) {
    facts.push({ icon: Building2, label: t(lang, 'drawer.units'), text: ticket.unit_names.join(', ') })
  }
  if (ticket.guest_names.length > 0) {
    facts.push({ icon: UserRound, label: t(lang, 'case.guest'), text: ticket.guest_names.join(', ') })
  }

  return (
    <section aria-labelledby={id} className="flex flex-col gap-6 rounded-card bg-card p-5">
      <h3 id={id} className="t-display-14m text-foreground">
        {t(lang, 'manage.title')}
      </h3>
      <PriorityControl ticket={ticket} lang={lang} actions={actions} />
      <OwnerControl ticket={ticket} lang={lang} actions={actions} />
      <StatusControl ticket={ticket} lang={lang} actions={actions} />
      {facts.length > 0 && (
        <ul className="t-sans-14 flex flex-col gap-2 border-t border-border pt-5">
          {facts.map(({ icon: Icon, label, text }) => (
            <li key={label} className="flex items-start gap-2.5 text-foreground">
              <Icon aria-hidden className="mt-0.5 size-4 shrink-0 text-foreground/70" />
              <span className="sr-only">{label}: </span>
              {text}
            </li>
          ))}
        </ul>
      )}
      {(ticket.parent_id || (ticket.children ?? []).length > 0) && (
        <ul className="t-sans-14 flex flex-col gap-2 border-t border-border pt-5">
          {ticket.parent_id && ticket.parent_number != null && (
            <li>
              <Link
                to={`/tickets/${ticket.parent_id}`}
                className="text-foreground underline underline-offset-4 hover:text-foreground/70"
              >
                {t(lang, 'fix.forGuest', { id: `ARB-${ticket.parent_number}` })}
              </Link>
            </li>
          )}
          {(ticket.children ?? []).map((child) => (
            <li key={child.id}>
              <Link
                to={`/tickets/${child.id}`}
                className="text-foreground underline underline-offset-4 hover:text-foreground/70"
              >
                {t(lang, 'fix.waiting', { id: `ARB-${child.number}`, name: 'Property Management' })}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
