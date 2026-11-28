import { useEffect, useId, useRef, useState, type KeyboardEvent, type RefObject } from 'react'
import { Bot, ChevronDown, Cog, HardHat, UserRound, X, type LucideIcon } from 'lucide-react'
import type { EventActor, EventView, TicketDetail } from '@/client/types.gen'
import { t, type Lang, type StringKey } from '@/lib/i18n'
import { useEscape } from '@/lib/useDismiss'
import { cn } from '@/lib/utils'
import { exactTime, humanize } from './format'
import { SectionHeading } from './CaseSections'

const actorIcon: Record<EventActor, LucideIcon> = {
  agent: Bot,
  human: UserRound,
  field: HardHat,
  system: Cog,
}

/** The last thing that happened, newest by time. Events arrive in write order. */
const newest = (events: EventView[]) => events.reduce<EventView | null>((a, e) => (!a || e.at >= a.at ? e : a), null)

/** Bottom of the sheet: one quiet row that opens the full agent activity in a dialog. */
export function ActivityRow({
  ticket,
  lang,
  onOpen,
  buttonRef,
}: {
  ticket: TicketDetail
  lang: Lang
  onOpen: () => void
  buttonRef: RefObject<HTMLButtonElement | null>
}) {
  const id = useId()
  const last = newest(ticket.events)
  return (
    <section aria-labelledby={id} className="flex items-center justify-between gap-4 border-t border-border pt-5">
      <div className="flex min-w-0 flex-col gap-1.5">
        <SectionHeading id={id}>{t(lang, 'case.activity')}</SectionHeading>
        <p className="t-sans-14 truncate text-foreground/70">
          {t(lang, 'activity.summary', { count: String(ticket.events.length) })}
          {last?.cause ? ` ${t(lang, 'activity.last', { cause: last.cause })}` : ''}
        </p>
      </div>
      <button
        ref={buttonRef}
        type="button"
        aria-haspopup="dialog"
        onClick={onOpen}
        className="btn btn-secondary shrink-0 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      >
        {t(lang, 'activity.open')}
      </button>
    </section>
  )
}

const FOCUSABLE = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/** Model-call facts first, then whatever else the event carries. Raw values, plainly labelled. */
function detailRows(event: EventView, lang: Lang): [string, string][] {
  const data = event.data
  const rows: [string, string][] = []
  const used = new Set<string>()
  const take = (key: string) => {
    used.add(key)
    return data[key]
  }
  const model = take('model')
  if (typeof model === 'string') rows.push([t(lang, 'activity.model'), model])
  const input = take('input_tokens')
  const output = take('output_tokens')
  if (typeof input === 'number' || typeof output === 'number') {
    rows.push([t(lang, 'activity.tokens'), t(lang, 'activity.tokenValue', { input: String(input ?? 0), output: String(output ?? 0) })])
  }
  const cost = take('cost_usd')
  if (typeof cost === 'number') rows.push([t(lang, 'activity.cost'), `$${cost.toFixed(4)}`])
  const latency = take('latency_ms')
  if (typeof latency === 'number') rows.push([t(lang, 'activity.latency'), `${latency} ms`])
  const confidence = take('confidence')
  if (typeof confidence === 'number') rows.push([t(lang, 'activity.confidence'), `${Math.round(confidence * 100)}%`])
  for (const [key, value] of Object.entries(data)) {
    if (used.has(key) || value === null || value === '' || value === undefined) continue
    rows.push([humanize(key), typeof value === 'string' ? value : JSON.stringify(value)])
  }
  return rows
}

function TimelineRow({ event, lang, last }: { event: EventView; lang: Lang; last: boolean }) {
  const [open, setOpen] = useState(false)
  const panel = useId()
  const Icon = actorIcon[event.actor]
  const rows = detailRows(event, lang)
  return (
    <li className="relative flex gap-3 pb-5">
      {!last && <span aria-hidden className="absolute top-9 bottom-1 left-4 w-px -translate-x-1/2 bg-border" />}
      <span aria-hidden className="relative flex size-8 shrink-0 items-center justify-center rounded-full bg-card">
        <Icon className="size-4 text-foreground" />
      </span>
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex items-center justify-between gap-2">
          <p className="t-sans-12 text-foreground/70">
            {exactTime(event.at, lang)} · {t(lang, `actor.${event.actor}` as StringKey)}
          </p>
          {rows.length > 0 && (
            <button
              type="button"
              aria-expanded={open}
              aria-controls={panel}
              onClick={() => setOpen(!open)}
              className="t-sans-12 -my-3 flex min-h-10 items-center gap-1.5 rounded-lg px-2 text-foreground/70 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
            >
              {t(lang, 'activity.details')}
              <ChevronDown aria-hidden className={cn('size-4 transition-transform', open && 'rotate-180')} />
            </button>
          )}
        </div>
        <p className="t-sans-14 text-foreground">{t(lang, `event.${event.kind}` as StringKey)}</p>
        {event.cause && <p className="t-sans-14 text-foreground/70">{event.cause}</p>}
        {open && rows.length > 0 && (
          <dl id={panel} className="t-sans-12 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 rounded-xl bg-card p-3">
            {rows.map(([label, value]) => (
              <div key={label} className="contents">
                <dt className="text-foreground/70">{label}</dt>
                <dd className="break-words text-foreground">{value}</dd>
              </div>
            ))}
          </dl>
        )}
      </div>
    </li>
  )
}

/** Centered dialog with the detailed activity: usage totals, a who filter and a vertical timeline. */
export function ActivityDialog({ ticket, lang, onClose }: { ticket: TicketDetail; lang: Lang; onClose: () => void }) {
  const titleId = useId()
  const dialog = useRef<HTMLDivElement>(null)
  const [agentOnly, setAgentOnly] = useState(true)
  useEscape(true, onClose)

  useEffect(() => {
    dialog.current?.focus()
  }, [])

  // Keep Tab inside the dialog.
  const trap = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Tab' || !dialog.current) return
    const items = [...dialog.current.querySelectorAll<HTMLElement>(FOCUSABLE)]
    if (items.length === 0) return
    const first = items[0]
    const last = items[items.length - 1]
    const active = document.activeElement
    if (event.shiftKey && (active === first || active === dialog.current)) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && active === last) {
      event.preventDefault()
      first.focus()
    }
  }

  const events = [...ticket.events].sort((a, b) => b.at.localeCompare(a.at))
  const shown = agentOnly ? events.filter((e) => e.actor === 'agent') : events
  const { llm } = ticket
  const stats: [string, string][] = [
    [t(lang, 'activity.calls'), String(llm.calls)],
    [t(lang, 'activity.tokens'), (llm.input_tokens + llm.output_tokens).toLocaleString(lang === 'de' ? 'de-DE' : 'en-GB')],
    [t(lang, 'activity.cost'), llm.cost_usd === null ? t(lang, 'drawer.notMeasured') : `$${llm.cost_usd.toFixed(4)}`],
  ]

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center bg-foreground/30 p-4"
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onKeyDown={trap}
        className="flex max-h-[85vh] w-full max-w-2xl flex-col gap-5 overflow-hidden rounded-3xl bg-background p-6 shadow-xl outline-none md:p-8"
      >
        <div className="flex items-start justify-between gap-4">
          <h2 id={titleId} className="t-display-24 text-foreground">
            {t(lang, 'case.activity')}
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label={t(lang, 'drawer.close')}
            className="shrink-0 rounded-md p-2 text-foreground/70 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          >
            <X aria-hidden className="size-5" />
          </button>
        </div>

        <dl className="grid grid-cols-3 gap-3">
          {stats.map(([label, value]) => (
            <div key={label} className="flex flex-col gap-1.5 rounded-xl bg-card p-3">
              <dt className="t-sans-12 text-foreground/70">{label}</dt>
              <dd className="t-sans-14 text-foreground">{value}</dd>
            </div>
          ))}
        </dl>

        <div role="group" aria-label={t(lang, 'activity.filter')} className="flex w-fit gap-1 rounded-lg bg-card p-1">
          {[true, false].map((only) => (
            <button
              key={String(only)}
              type="button"
              aria-pressed={agentOnly === only}
              onClick={() => setAgentOnly(only)}
              className={cn(
                't-sans-12 min-h-10 rounded-md px-3 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
                agentOnly === only ? 'bg-background text-foreground ring-1 ring-inset ring-foreground/40' : 'text-foreground/70',
              )}
            >
              {t(lang, only ? 'activity.agentOnly' : 'activity.everyone')}
            </button>
          ))}
        </div>

        {shown.length === 0 ? (
          <p className="t-sans-14 text-foreground/70">{t(lang, 'drawer.noEvents')}</p>
        ) : (
          <ol className="-mx-2 flex flex-col overflow-y-auto px-2">
            {shown.map((event, index) => (
              <TimelineRow key={`${event.at}-${index}`} event={event} lang={lang} last={index === shown.length - 1} />
            ))}
          </ol>
        )}
      </div>
    </div>
  )
}
