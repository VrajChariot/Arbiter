import { useDraggable } from '@dnd-kit/core'
import { Clock, Flag } from 'lucide-react'
import { Link } from 'react-router'
import { Chip } from '@/components/ui/chip'
import type { TicketSummary } from '@/client/types.gen'
import { t, type Lang } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { exactTime, relativeTime } from './format'
import { priorityKey, priorityTone, statusKey, statusTone } from './labels'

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
  const units = ticket.unit_names.join(', ')
  const issues = ticket.issues ?? []
  const drag = useDraggable({ id: ticket.id, disabled: !draggable })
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
        'flex flex-col gap-2 rounded-card border border-border bg-card p-4 transition-colors hover:bg-background',
        'focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
        active && 'border-foreground',
        drag.isDragging && 'opacity-70 shadow-lg',
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="t-mono-12uc text-foreground/70">ARB-{ticket.number}</span>
        <div className="flex flex-wrap gap-1.5">
          <Chip tone={priorityTone[ticket.priority]}>{t(lang, priorityKey(ticket.priority))}</Chip>
          <Chip tone={statusTone[ticket.status]}>{t(lang, statusKey(ticket.status))}</Chip>
          {ticket.unit_held && <Chip tone="warn">{t(lang, 'board.unitHeld')}</Chip>}
          {ticket.overdue && (
            <Chip tone="warn">
              <Clock aria-hidden className="size-3.5" />
              {t(lang, 'board.overdue')}
            </Chip>
          )}
          {issues.length > 0 && (
            <Chip tone="info" title={issues.map((issue) => issue.message).join('\n')}>
              <Flag aria-hidden className="size-3.5" />
              {t(lang, 'board.flagged', { count: String(issues.length) })}
            </Chip>
          )}
        </div>
      </div>
      <p className="t-sans-14 line-clamp-2 font-medium text-foreground">{ticket.title}</p>
      {units && <p className="t-sans-12 truncate text-foreground/70">{units}</p>}
      <p className="t-sans-12 truncate text-foreground">{ticket.owner_line}</p>
      <div className="t-sans-12 flex items-center justify-between gap-2 text-foreground/70">
        <span>
          {t(lang, 'board.tasks', { done: String(ticket.task_counts.done), open: String(ticket.task_counts.open) })}
        </span>
        <span title={exactTime(ticket.updated_at, lang)}>{relativeTime(ticket.updated_at, lang)}</span>
      </div>
    </Link>
  )
}
