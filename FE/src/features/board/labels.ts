import type { Priority, TaskStatus, TaskView, TicketStatus, TicketSummary } from '@/client/types.gen'
import type { ChipTone } from '@/components/ui/chip'
import { t, type Lang, type StringKey } from '@/lib/i18n'

/** Five columns from UX_GUIDELINES 6.6; `done` gathers both resolved statuses. */
export type ColumnKey = 'open' | 'in_progress' | 'waiting' | 'close_proposed' | 'done'

export const COLUMNS: { key: ColumnKey; statuses: TicketStatus[] }[] = [
  { key: 'open', statuses: ['open'] },
  { key: 'in_progress', statuses: ['in_progress'] },
  { key: 'waiting', statuses: ['waiting'] },
  { key: 'close_proposed', statuses: ['close_proposed'] },
  { key: 'done', statuses: ['resolved_by_agent', 'resolved'] },
]

/** How many Done tickets show before "Show all". */
export const DONE_PREVIEW = 10

export const statusTone: Record<TicketStatus, ChipTone> = {
  open: 'info',
  in_progress: 'info',
  waiting: 'warn',
  close_proposed: 'warn',
  resolved_by_agent: 'ok',
  resolved: 'neutral',
}

export const priorityTone: Record<Priority, ChipTone> = {
  low: 'neutral',
  medium: 'info',
  high: 'warn',
  urgent: 'danger',
}

export const taskTone: Record<TaskStatus, ChipTone> = {
  todo: 'neutral',
  in_progress: 'info',
  waiting: 'warn',
  done: 'ok',
  cancelled: 'neutral',
}

export const statusKey = (status: TicketStatus) => `status.${status}` as StringKey
export const priorityKey = (priority: Priority) => `priority.${priority}` as StringKey
export const taskKey = (status: TaskStatus) => `task.${status}` as StringKey

/** Open means not finished: to do, in progress or waiting. */
export const isOpenTask = (task: TaskView) => task.status !== 'done' && task.status !== 'cancelled'

/** The task that decides the next step: the first open one. */
export const leadTask = (tasks: TaskView[]) => tasks.find(isOpenTask)

/** Dot per priority; urgent and high stand out, the rest stay quiet. */
export const priorityDot: Record<Priority, string> = {
  low: 'bg-foreground/25',
  medium: 'bg-foreground/50',
  high: 'bg-warning ring-1 ring-inset ring-foreground/20',
  urgent: 'bg-destructive',
}

/** Backend text for an undecided owner (domain/tasks.py NOT_DECIDED). */
const NOT_DECIDED = 'not decided yet'

/** Splits `Fix: {team · assignee} · Guest: {guest}`; any other shape stays whole in `fix`. */
export function splitOwnerLine(line: string): { fix: string; guest: string | null } {
  const match = /^Fix: (.*) · Guest: (.*)$/.exec(line)
  return match ? { fix: match[1], guest: match[2] } : { fix: line, guest: null }
}

/** Human owner text: `Team - Name`, with "not decided yet" shown as Unassigned. */
export function ownerText(segment: string, lang: Lang): string {
  return segment.replaceAll(NOT_DECIDED, t(lang, 'drawer.unassigned')).replaceAll(' · ', ' - ')
}

/** Newest first; Done additionally capped by the caller. */
export function groupTickets(tickets: TicketSummary[]): Record<ColumnKey, TicketSummary[]> {
  const sorted = [...tickets].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
  const groups = Object.fromEntries(COLUMNS.map((c) => [c.key, [] as TicketSummary[]])) as Record<
    ColumnKey,
    TicketSummary[]
  >
  for (const ticket of sorted) {
    const column = COLUMNS.find((c) => c.statuses.includes(ticket.status))
    if (column) groups[column.key].push(ticket)
  }
  return groups
}
