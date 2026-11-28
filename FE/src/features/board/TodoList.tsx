import { useId, useState } from 'react'
import { Check, Circle } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { TaskView, TicketDetail } from '@/client/types.gen'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import type { CaseActions } from './caseActions'
import { SectionHeading } from './CaseSections'
import { dueTime, humanize } from './format'
import { isOpenTask } from './labels'

const fieldClass = 't-sans-14 rounded-card border border-border bg-background p-2 text-foreground'
const rowButton =
  'flex min-h-10 w-full items-start gap-3 rounded-lg py-2 text-left focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none'

/** A prompt that fits the task, so the person knows what to write. */
function notePlaceholder(task: TaskView, lang: Lang): string {
  if (task.kind === 'guest_contact') return t(lang, 'todo.hint.guest')
  if (task.kind === 'owner_consent' || /owner|contact|call|reach|ask/i.test(task.title)) {
    return t(lang, 'todo.hint.contact')
  }
  if (task.kind === 'fix' || task.kind === 'cleaning') return t(lang, 'todo.hint.fix')
  if (task.kind === 'approval') return t(lang, 'todo.hint.decide')
  return t(lang, 'todo.hint.default')
}

/** `datetime-local` wants local time without a zone. */
function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function taskMeta(task: TaskView, lang: Lang): string {
  const parts = [humanize(task.team), task.assignee_name ?? t(lang, 'drawer.unassigned')]
  if (task.due_at) parts.push(t(lang, 'drawer.due', { when: dueTime(task.due_at, lang) }))
  return parts.join(' · ')
}

function OpenTask({ task, lang, actions }: { task: TaskView; lang: Lang; actions: CaseActions }) {
  const panel = useId()
  const [expanded, setExpanded] = useState(false)
  const candidates = actions.candidatesFor(task.team)
  const currentAssignee = candidates.find((user) => user.name === task.assignee_name)?.id ?? ''
  const [note, setNote] = useState('')
  const [assignee, setAssignee] = useState(currentAssignee)
  const [due, setDue] = useState(toLocalInput(task.due_at))
  const [saved, setSaved] = useState(false)
  const mine = actions.editTask.variables?.taskId === task.id
  const dirty = note.trim() !== '' || assignee !== currentAssignee || due !== toLocalInput(task.due_at)

  const submit = (done: boolean) => {
    const body: Parameters<CaseActions['editTask']['mutate']>[0]['body'] = {}
    if (done) body.status = 'done'
    if (note.trim()) body.note = note.trim()
    if (assignee !== currentAssignee && assignee) body.assignee_user_id = assignee
    if (due !== toLocalInput(task.due_at) && due) body.due_at = new Date(due).toISOString()
    setSaved(false)
    actions.editTask.mutate(
      { taskId: task.id, body },
      {
        onSuccess: () => {
          setNote('')
          setSaved(!done)
        },
      },
    )
  }

  return (
    <li>
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={panel}
        onClick={() => setExpanded(!expanded)}
        className={rowButton}
      >
        <Circle aria-hidden className="mt-0.5 size-5 shrink-0 text-foreground/50" />
        <span className="flex min-w-0 flex-col gap-1.5">
          <span className="t-sans-14 text-foreground">{task.title}</span>
          <span className="t-sans-12 text-foreground/70">{taskMeta(task, lang)}</span>
          {task.last_note && <span className="t-sans-12 line-clamp-2 text-foreground">{task.last_note}</span>}
        </span>
      </button>
      {expanded && (
        <form
          id={panel}
          className="mb-3 ml-8 flex flex-col gap-3 rounded-xl bg-card p-4"
          onSubmit={(event) => {
            event.preventDefault()
            if (dirty) submit(false)
          }}
        >
          <label className="t-sans-14 flex flex-col gap-1.5">
            <span className="t-sans-12 text-foreground/70">{t(lang, 'todo.note')}</span>
            <textarea
              value={note}
              onChange={(e) => {
                setNote(e.target.value)
                setSaved(false)
              }}
              rows={3}
              placeholder={notePlaceholder(task, lang)}
              className={fieldClass}
            />
          </label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5">
              <span className="t-sans-12 text-foreground/70">{t(lang, 'actions.assignee')}</span>
              <select value={assignee} onChange={(e) => setAssignee(e.target.value)} className={fieldClass}>
                {currentAssignee === '' && (
                  <option value="">{task.assignee_name ?? t(lang, 'actions.assigneePick')}</option>
                )}
                {candidates.map((user) => (
                  <option key={user.id} value={user.id}>
                    {user.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="t-sans-12 text-foreground/70">{t(lang, 'todo.due')}</span>
              <input type="datetime-local" value={due} onChange={(e) => setDue(e.target.value)} className={fieldClass} />
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              type="submit"
              variant="secondary"
              className="disabled:text-foreground/40"
              disabled={!dirty || actions.busy}
              loading={mine && actions.editTask.isPending && !actions.editTask.variables?.body.status}
            >
              {t(lang, 'todo.save')}
            </Button>
            <Button
              type="button"
              variant="primary"
              disabled={actions.busy}
              loading={mine && actions.editTask.isPending && actions.editTask.variables?.body.status === 'done'}
              onClick={() => submit(true)}
            >
              {t(lang, 'todo.done')}
            </Button>
            <p role="status" className="t-sans-12 text-foreground/70">
              {saved ? t(lang, 'todo.saved') : ''}
            </p>
          </div>
          {mine && actions.editTask.isError && (
            <p role="alert" className="t-sans-12 text-foreground">
              {errorMessage(actions.editTask.error, t(lang, 'error.generic'))}
            </p>
          )}
        </form>
      )}
    </li>
  )
}

function DoneTask({ task, lang, actions }: { task: TaskView; lang: Lang; actions: CaseActions }) {
  const mine = actions.editTask.variables?.taskId === task.id
  return (
    <li className="flex items-start gap-3 py-2">
      <Check aria-hidden className="mt-0.5 size-5 shrink-0 text-foreground/50" />
      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <p className="t-sans-14 text-foreground/70">{task.title}</p>
        <p className="t-sans-12 text-foreground/70">{taskMeta(task, lang)}</p>
        {task.last_note && <p className="t-sans-12 text-foreground">{task.last_note}</p>}
        {mine && actions.editTask.isError && (
          <p role="alert" className="t-sans-12 text-foreground">
            {errorMessage(actions.editTask.error, t(lang, 'error.generic'))}
          </p>
        )}
      </div>
      <button
        type="button"
        disabled={actions.busy}
        onClick={() => actions.editTask.mutate({ taskId: task.id, body: { status: 'in_progress' } })}
        className="t-sans-12 min-h-10 shrink-0 rounded-lg px-3 text-foreground hover:bg-card focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:text-foreground/40"
      >
        {t(lang, 'todo.reopen')}
      </button>
    </li>
  )
}

/** The agent's tasks, editable by a person: open ones expand into a note editor, finished ones can be reopened. */
export function TodoList({ ticket, lang, actions }: { ticket: TicketDetail; lang: Lang; actions: CaseActions }) {
  const id = useId()
  const open = ticket.tasks.filter(isOpenTask)
  const done = ticket.tasks.filter((task) => task.status === 'done')
  return (
    <section aria-labelledby={id} className="flex flex-col gap-2">
      <SectionHeading
        id={id}
        aside={t(lang, 'todo.progress', { done: String(done.length), total: String(open.length + done.length) })}
      >
        {t(lang, 'todo.title')}
      </SectionHeading>
      {open.length + done.length === 0 ? (
        <p className="t-sans-14 text-foreground/70">{t(lang, 'drawer.noTasks')}</p>
      ) : (
        <ul className="flex flex-col divide-y divide-border">
          {open.map((task) => (
            <OpenTask key={task.id} task={task} lang={lang} actions={actions} />
          ))}
          {done.map((task) => (
            <DoneTask key={task.id} task={task} lang={lang} actions={actions} />
          ))}
        </ul>
      )}
    </section>
  )
}
