import { useDraggable } from '@dnd-kit/core'
import { Lock } from 'lucide-react'
import { Link } from 'react-router'
import { Chip } from '@/components/ui/chip'
import type { TicketSummary } from '@/client/types.gen'
import { t, type Lang } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { exactTime, relativeTime } from './format'
import { ownerText, priorityDot, priorityKey, splitOwnerLine } from './labels'

/** One case on the board. The column already says the status, so no status chip here. */
export function TicketCard({
  ticket,
  lang,
  active,
  draggable,
}: {
  ticket: TicketSummary
  lang: Lang
  active: boolean
  draggable: boolean
}) {
  const drag = useDraggable({ id: ticket.id, disabled: !draggable })
  const issues = ticket.issues ?? []
  const total = ticket.task_counts.done + ticket.task_counts.open
  const progress = total > 0 ? Math.round((ticket.task_counts.done / total) * 100) : 0
  const { fix } = splitOwnerLine(ticket.owner_line)
  const guest = ticket.guest_names[0]?.split(' ')[0]
  const place = [ticket.unit_names.join(', '), guest].filter(Boolean).join(' · ')
  const alerts = issues.map((issue) => issue.message).join('\n')

  return (
    <Link
      ref={drag.setNodeRef}
      {...drag.attributes}
      {...drag.listeners}
      to={`?ticket=${encodeURIComponent(ticket.id)}`}
      data-ticket-card={ticket.id}
      preventScrollReset
      aria-current={active ? 'true' : undefined}
      style={drag.transform ? { transform: `translate3d(${drag.transform.x}px, ${drag.transform.y}px, 0)` } : undefined}
      className={cn(
        'flex flex-col gap-2.5 rounded-xl border border-border bg-card p-4 transition-colors',
        'hover:shadow-[inset_0_0_0_9999px_var(--background-hover-on-light)]',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
        active && 'border-foreground',
        drag.isDragging && 'opacity-70 shadow-lg',
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="t-mono-12uc text-foreground/70">ARB-{ticket.number}</span>
        <span className="t-sans-12 text-foreground/70" title={exactTime(ticket.updated_at, lang)}>
          {relativeTime(ticket.updated_at, lang)}
        </span>
      </div>
      <p className="t-display-16 line-clamp-2 text-foreground">{ticket.title}</p>
      {place && <p className="t-sans-12 truncate text-foreground/70">{place}</p>}
      <p className="t-sans-12 truncate text-foreground">{t(lang, 'board.owner', { who: ownerText(fix, lang) })}</p>
      <div className="flex items-center gap-3">
        <span className="t-sans-12 flex shrink-0 items-center gap-1.5 text-foreground">
          <span aria-hidden className={cn('size-1.5 rounded-full', priorityDot[ticket.priority])} />
          {t(lang, priorityKey(ticket.priority))}
        </span>
        <div className="t-sans-12 flex min-w-0 flex-1 items-center gap-2 text-foreground/70">
          <span className="shrink-0">
            {t(lang, 'board.taskProgress', { done: String(ticket.task_counts.done), total: String(total) })}
          </span>
          <span aria-hidden className="h-1 flex-1 overflow-hidden rounded-full bg-foreground/10">
            <span className="block h-full bg-foreground" style={{ width: `${progress}%` }} />
          </span>
        </div>
        {ticket.overdue ? (
          <Chip tone="warn">{t(lang, 'board.overdue')}</Chip>
        ) : (
          issues.length > 0 && (
            <Chip tone="info" title={alerts}>
              {t(lang, 'board.alerts', { count: String(issues.length) })}
            </Chip>
          )
        )}
        {ticket.unit_held && (
          <span role="img" aria-label={t(lang, 'board.unitHeld')} title={t(lang, 'board.unitHeld')} className="shrink-0 text-foreground/70">
            <Lock aria-hidden className="size-4" />
          </span>
        )}
      </div>
    </Link>
  )
}
