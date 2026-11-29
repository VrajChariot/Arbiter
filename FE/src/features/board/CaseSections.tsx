import { useId, useState, type ReactNode } from 'react'
import { ChevronDown } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import type { TicketDetail } from '@/client/types.gen'
import { useMe } from '@/features/auth/useMe'
import { t, type Lang } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { dueTime, humanize } from './format'
import { leadTask, ownerText, splitOwnerLine } from './labels'
import { DemoReply } from './TicketActions'
import { useBlockUnit, type CaseActions } from './caseActions'
import { UnitHolds } from './UnitHolds'

const inputClass = 't-sans-14 rounded-card border border-border bg-background p-2 text-foreground'

/** Section heading in the display face. Sentence case, one heading per section. */
export function SectionHeading({ id, children, aside }: { id: string; children: ReactNode; aside?: string }) {
  return (
    <h3 id={id} className="t-display-14m text-foreground">
      {children}
      {aside && <span className="t-sans-12 ml-2 text-foreground/70">{aside}</span>}
    </h3>
  )
}

/** The one thing that needs doing now, in priority order. Lime for actions, warn for waiting, quiet otherwise. */
export function NextStep({ ticket, lang, actions }: { ticket: TicketDetail; lang: Lang; actions: CaseActions }) {
  const id = useId()
  const me = useMe().data
  const [mode, setMode] = useState<'idle' | 'close' | 'keep'>('idle')
  const [note, setNote] = useState('')
  const [reason, setReason] = useState('')
  const [assignee, setAssignee] = useState('')

  const lead = leadTask(ticket.tasks)
  const hold = ticket.unit_holds.find((h) => h.status === 'release_proposed')
  const canRelease =
    me?.role === 'manager' || me?.team === 'property_management' || (me != null && me.id === ticket.guest_owner_id)
  const { fix } = splitOwnerLine(ticket.owner_line)

  const closeDraft =
    ticket.resolution_note ??
    [...ticket.events].reverse().find((e) => e.kind === 'task_done' || e.kind === 'fix_confirmed')?.cause ??
    ''

  const shell = (tone: string, body: ReactNode) => (
    <section aria-labelledby={id} className={cn('flex flex-col gap-4 rounded-card p-5', tone)}>
      <p className="t-sans-12">{t(lang, 'next.label')}</p>
      {body}
    </section>
  )

  if (ticket.status === 'close_proposed') {
    return shell(
      'bg-accent text-accent-foreground',
      <>
        <h3 id={id} className="t-display-24">
          {t(lang, 'next.readyToClose')}
        </h3>
        {mode === 'close' && (
          <form
            className="flex flex-col gap-3"
            onSubmit={(event) => {
              event.preventDefault()
              if (note.trim()) actions.confirm.mutate(note.trim())
            }}
          >
            <label className="t-sans-14 flex flex-col gap-1.5">
              <span>{t(lang, 'actions.resolutionNote')}</span>
              <textarea
                value={note}
                onChange={(e) => setNote(e.target.value)}
                rows={3}
                className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
              />
            </label>
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={!note.trim() || actions.busy} loading={actions.confirm.isPending}>
                {t(lang, 'actions.confirm')}
              </Button>
              <Button type="button" variant="secondary" onClick={() => setMode('idle')}>
                {t(lang, 'next.cancel')}
              </Button>
            </div>
          </form>
        )}
        {mode === 'keep' && (
          <form
            className="flex flex-col gap-3"
            onSubmit={(event) => {
              event.preventDefault()
              if (reason.trim()) actions.reject.mutate(reason.trim())
            }}
          >
            <label className="t-sans-14 flex flex-col gap-1.5">
              <span>{t(lang, 'actions.rejectReason')}</span>
              <input value={reason} onChange={(e) => setReason(e.target.value)} className={inputClass} />
            </label>
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={!reason.trim() || actions.busy} loading={actions.reject.isPending}>
                {t(lang, 'next.keepOpen')}
              </Button>
              <Button type="button" variant="secondary" onClick={() => setMode('idle')}>
                {t(lang, 'next.cancel')}
              </Button>
            </div>
          </form>
        )}
        {mode === 'idle' && (
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              onClick={() => {
                setNote(closeDraft)
                setMode('close')
              }}
            >
              {t(lang, 'actions.confirm')}
            </Button>
            <Button type="button" variant="secondary" onClick={() => setMode('keep')}>
              {t(lang, 'next.keepOpen')}
            </Button>
          </div>
        )}
      </>,
    )
  }

  if (hold) {
    return shell(
      'bg-accent text-accent-foreground',
      <>
        <h3 id={id} className="t-display-24">
          {t(lang, 'next.holdFixed')}
        </h3>
        {canRelease ? (
          <>
            <p className="t-sans-14">{t(lang, 'next.holdHint')}</p>
            <Button
              type="button"
              className="self-start"
              onClick={() => {
                const field = document.getElementById(`hold-note-${hold.id}`)
                field?.scrollIntoView({ block: 'center' })
                field?.focus()
              }}
            >
              {t(lang, 'next.releaseHold')}
            </Button>
          </>
        ) : (
          <p className="t-sans-14">{t(lang, 'board.holdNotAllowed')}</p>
        )}
      </>,
    )
  }

  if (lead && !lead.assignee_name) {
    return shell(
      'bg-accent text-accent-foreground',
      <>
        <h3 id={id} className="t-display-24">
          {t(lang, 'next.nobodyAssigned')}
        </h3>
        <p className="t-sans-14">{lead.title}</p>
        {actions.candidates.length === 0 ? (
          <p className="t-sans-14">{t(lang, 'actions.noAssignees')}</p>
        ) : (
          <form
            className="flex flex-wrap items-end gap-3"
            onSubmit={(event) => {
              event.preventDefault()
              if (assignee) actions.assign.mutate(assignee)
            }}
          >
            <label className="t-sans-14 flex min-w-48 flex-col gap-1.5">
              <span>{t(lang, 'actions.assignee')}</span>
              <select value={assignee} onChange={(e) => setAssignee(e.target.value)} className={inputClass}>
                <option value="">{t(lang, 'actions.assigneePick')}</option>
                {actions.candidates.map((user) => (
                  <option key={user.id} value={user.id}>
                    {user.name}
                  </option>
                ))}
              </select>
            </label>
            <Button type="submit" disabled={!assignee || actions.busy} loading={actions.assign.isPending}>
              {t(lang, 'actions.assign')}
            </Button>
          </form>
        )}
      </>,
    )
  }

  return shell(
    'bg-card text-card-foreground',
    <>
      <h3 id={id} className="t-display-24">
        {t(lang, 'next.nothing')}
      </h3>
      <p className="t-sans-14 text-foreground/70">{t(lang, 'board.owner', { who: ownerText(fix, lang) })}</p>
    </>,
  )
}

/** Plain-language flags from the ticket summary: two lines, the rest behind a button. */
export function NeedsAttention({ ticket, lang }: { ticket: TicketDetail; lang: Lang }) {
  const id = useId()
  const [all, setAll] = useState(false)
  const block = useBlockUnit(ticket)
  const issues = ticket.issues ?? []
  const suggestsHold = issues.some((issue) => issue.code === 'hold_suggested')
  if (issues.length === 0) return null
  const shown = all ? issues : issues.slice(0, 2)
  return (
    <section aria-labelledby={id} className="flex flex-col gap-2">
      <SectionHeading id={id}>{t(lang, 'case.attention')}</SectionHeading>
      <ul className="t-sans-14 flex list-disc flex-col gap-1.5 pl-5 text-foreground">
        {shown.map((issue, index) => (
          <li key={index}>{issue.message}</li>
        ))}
      </ul>
      {suggestsHold && (
        <div className="flex flex-col gap-2">
          <Button
            variant="secondary"
            className="w-fit"
            loading={block.isPending}
            disabled={!ticket.unit_ids?.length}
            onClick={() => block.mutate()}
          >
            {t(lang, 'fix.block')}
          </Button>
          <p className="t-sans-12 text-foreground/70">{t(lang, 'fix.blockHelp', { name: 'Property Management' })}</p>
          {block.isError && <p className="t-sans-14 text-foreground">{t(lang, 'error.generic')}</p>}
        </div>
      )}
      {issues.length > 2 && (
        <button
          type="button"
          onClick={() => setAll(!all)}
          className="t-sans-12 -ml-2 min-h-10 self-start rounded-lg px-2 text-foreground/70 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {all ? t(lang, 'case.showLess') : t(lang, 'case.showMore', { count: String(issues.length - 2) })}
        </button>
      )}
    </section>
  )
}

/** One status sentence from the lead task: who has it, and when it is due. */
function statusLine(ticket: TicketDetail, lang: Lang): string {
  if (ticket.status === 'resolved' || ticket.status === 'resolved_by_agent') return t(lang, 'happening.resolved')
  if (ticket.status === 'close_proposed') return t(lang, 'happening.closeProposed')
  const lead = leadTask(ticket.tasks)
  if (!lead) return t(lang, 'happening.noTask')
  const parts = [
    lead.waiting_on
      ? t(lang, 'happening.waiting', { who: lead.waiting_on })
      : lead.assignee_name
        ? t(lang, 'happening.with', { who: `${lead.assignee_name} (${humanize(lead.team)})` })
        : t(lang, 'happening.nobody', { team: humanize(lead.team) }),
  ]
  if (lead.due_at) {
    const when = dueTime(lead.due_at, lang)
    parts.push(ticket.overdue ? t(lang, 'happening.overdue', { when }) : t(lang, 'happening.due', { when }))
  }
  return parts.join(', ')
}

/** The case in one paragraph for a manager, one status line, and what the agent tried and suggests. */
export function WhatsHappening({ ticket, lang }: { ticket: TicketDetail; lang: Lang }) {
  const id = useId()
  const story = [ticket.what, ticket.why].filter(Boolean).join(' ') || ticket.summary
  const card = ticket.handoff_card
  const rows: [string, string][] = []
  if (card?.tried) rows.push([t(lang, 'happening.tried'), card.tried])
  if (card?.recommendation) rows.push([t(lang, 'happening.suggested'), card.recommendation])
  const resolved = ticket.status === 'resolved' || ticket.status === 'resolved_by_agent'
  if (resolved && ticket.resolution_note) rows.push([t(lang, 'happening.resolution'), ticket.resolution_note])
  return (
    <section aria-labelledby={id} className="flex flex-col gap-3">
      <SectionHeading id={id}>{t(lang, 'case.happening')}</SectionHeading>
      <p className="t-sans-14 text-foreground">{story}</p>
      <p className="t-display-14m text-foreground">{statusLine(ticket, lang)}</p>
      {rows.length > 0 && (
        <dl className="t-sans-14 flex flex-col gap-2">
          {rows.map(([label, value]) => (
            <div key={label} className="grid gap-x-4 gap-y-1 sm:grid-cols-[8rem_1fr]">
              <dt className="t-sans-12 text-foreground/70 sm:pt-1">{label}</dt>
              <dd className="text-foreground">{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  )
}

export function HoldSection({ ticket, lang }: { ticket: TicketDetail; lang: Lang }) {
  const id = useId()
  if (ticket.unit_holds.length === 0) return null
  return (
    <section aria-labelledby={id} className="flex flex-col gap-3 rounded-card bg-card p-5">
      <SectionHeading id={id}>{t(lang, 'board.holdTitle')}</SectionHeading>
      <UnitHolds holds={ticket.unit_holds} lang={lang} guestOwnerId={ticket.guest_owner_id} />
    </section>
  )
}

/** Demo-only controls, collapsed by default and marked as such. */
export function DemoSection({ lang, actions }: { lang: Lang; actions: CaseActions }) {
  return (
    <details className="group rounded-card bg-card">
      <summary className="flex min-h-10 cursor-pointer list-none items-center justify-between gap-2 rounded-card px-5 py-3 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
        <span className="t-display-14m flex items-center gap-2 text-foreground">
          {t(lang, 'case.demo')}
          <Chip tone="neutral">{t(lang, 'case.demoChip')}</Chip>
        </span>
        <ChevronDown aria-hidden className="size-4 shrink-0 transition-transform group-open:rotate-180" />
      </summary>
      <div className="px-5 pb-5">
        <DemoReply lang={lang} actions={actions} />
      </div>
    </details>
  )
}
