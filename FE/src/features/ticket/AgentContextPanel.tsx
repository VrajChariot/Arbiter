import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { deleteUnitKnowledge, getAgentContext, updateAgentContext, updateUnitKnowledge } from '@/client/sdk.gen'
import type { AgentContextView, UnitKnowledgeView } from '@/client/types.gen'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { useMe } from '@/features/auth/useMe'
import { SectionHeading } from '@/features/board/CaseSections'
import { ticketKeys } from '@/features/board/queries'
import { errorMessage } from '@/lib/api'
import { t } from '@/lib/i18n'

const textareaClass = 't-sans-14 rounded-card border border-border bg-background p-3 text-foreground'

const agentContextKey = (ticketId: string) => [...ticketKeys.all, 'agent-context', ticketId] as const

/** "What the agent knows" for one ticket: its own context, and what the apartment has learned. */
export function AgentContextPanel({ ticketId }: { ticketId: string }) {
  const context = useQuery({
    queryKey: agentContextKey(ticketId),
    queryFn: async () => (await getAgentContext({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    retry: false,
  })

  if (context.isPending) return <AgentContextSkeleton />
  if (context.isError) {
    return (
      <Card className="flex flex-col gap-3 p-4">
        <p className="t-sans-14 text-foreground">{errorMessage(context.error, t('en', 'agentctx.error'))}</p>
        <Button className="w-fit" variant="secondary" onClick={() => void context.refetch()}>
          {t('en', 'agentctx.retry')}
        </Button>
      </Card>
    )
  }
  return <AgentContextBody ticketId={ticketId} view={context.data} />
}

function AgentContextSkeleton() {
  return (
    <div className="flex flex-col gap-4" aria-busy="true">
      <Skeleton className="h-40 w-full" />
      <Skeleton className="h-28 w-full" />
    </div>
  )
}

function AgentContextBody({ ticketId, view }: { ticketId: string; view: AgentContextView }) {
  const qc = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [flash, setFlash] = useState(0)
  const [draft, setDraft] = useState({ what: '', why: '', notes: '' })

  const save = useMutation({
    mutationFn: async () =>
      (
        await updateAgentContext({
          path: { ticket_id: ticketId },
          body: { what: draft.what.trim(), why: draft.why.trim(), notes: draft.notes.trim() },
          throwOnError: true,
        })
      ).data,
    onSuccess: () => {
      toast.success(t('en', 'agentctx.saved'))
      setEditing(false)
      setFlash((n) => n + 1)
      void qc.invalidateQueries({ queryKey: ticketKeys.all })
    },
  })

  function startEdit() {
    setDraft({ what: view.what ?? '', why: view.why ?? '', notes: view.notes ?? '' })
    save.reset()
    setEditing(true)
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    save.mutate()
  }

  return (
    <div className="flex flex-col gap-6">
      <section aria-labelledby="agentctx-ticket" className="flex flex-col gap-3">
        <SectionHeading id="agentctx-ticket">{t('en', 'agentctx.ticket')}</SectionHeading>
        <div key={flash} className={flash > 0 ? 'update-highlight rounded-card' : undefined}>
          <Card className="flex flex-col gap-4 p-4">
            {editing ? (
              <form onSubmit={onSubmit} className="flex flex-col gap-3">
                <label className="flex flex-col gap-1">
                  <span className="t-sans-12 text-foreground/70">{t('en', 'agentctx.what')}</span>
                  <textarea
                    className={textareaClass}
                    rows={2}
                    maxLength={500}
                    value={draft.what}
                    onChange={(e) => setDraft({ ...draft, what: e.target.value })}
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="t-sans-12 text-foreground/70">{t('en', 'agentctx.why')}</span>
                  <textarea
                    className={textareaClass}
                    rows={2}
                    maxLength={500}
                    value={draft.why}
                    onChange={(e) => setDraft({ ...draft, why: e.target.value })}
                  />
                </label>
                <label className="flex flex-col gap-1">
                  <span className="t-sans-12 text-foreground/70">{t('en', 'agentctx.notes')}</span>
                  <textarea
                    className={textareaClass}
                    rows={5}
                    maxLength={2000}
                    value={draft.notes}
                    onChange={(e) => setDraft({ ...draft, notes: e.target.value })}
                  />
                </label>
                {save.isError && (
                  <p className="t-sans-14 text-foreground">{errorMessage(save.error, t('en', 'error.generic'))}</p>
                )}
                <div className="flex flex-wrap gap-2">
                  <Button type="submit" variant="primary" loading={save.isPending}>
                    {t('en', 'agentctx.save')}
                  </Button>
                  <Button variant="secondary" onClick={() => setEditing(false)} disabled={save.isPending}>
                    {t('en', 'agentctx.cancel')}
                  </Button>
                </div>
              </form>
            ) : (
              <>
                <ContextField label={t('en', 'agentctx.what')} value={view.what} />
                <ContextField label={t('en', 'agentctx.why')} value={view.why} />
                <ContextField
                  label={t('en', 'agentctx.notes')}
                  value={view.notes}
                  empty={t('en', 'agentctx.notesEmpty')}
                />
                <div className="flex flex-wrap items-center justify-between gap-3">
                  {view.edited_at ? (
                    <span className="t-mono-12 text-foreground/70">
                      {t('en', 'agentctx.edited', {
                        name: view.edited_by_name ?? '',
                        time: formatWhen(view.edited_at),
                      })}
                    </span>
                  ) : (
                    <span />
                  )}
                  <Button variant="secondary" onClick={startEdit}>
                    {t('en', 'agentctx.edit')}
                  </Button>
                </div>
              </>
            )}
          </Card>
        </div>
      </section>

      <UnitBlock ticketId={ticketId} view={view} />
    </div>
  )
}

function ContextField({ label, value, empty }: { label: string; value: string | null | undefined; empty?: string }) {
  const text = value?.trim()
  return (
    <div className="flex flex-col gap-1">
      <span className="t-sans-12 text-foreground/70">{label}</span>
      {text ? (
        <p className="t-sans-14 whitespace-pre-wrap text-foreground">{text}</p>
      ) : (
        empty && <p className="t-sans-14 text-foreground/70">{empty}</p>
      )}
    </div>
  )
}

function UnitBlock({ ticketId, view }: { ticketId: string; view: AgentContextView }) {
  const me = useMe().data
  const canManage = me?.role === 'manager'
  const learned = view.learned ?? []
  const imported = view.imported ?? []

  return (
    <section aria-labelledby="agentctx-unit" className="flex flex-col gap-3">
      <SectionHeading id="agentctx-unit" aside={view.unit_name ?? undefined}>
        {t('en', 'agentctx.unit')}
      </SectionHeading>
      <Card className="flex flex-col gap-4 p-4">
        <div className="flex flex-col gap-3">
          <span className="t-sans-12 text-foreground/70">
            {t('en', 'agentctx.learned', { n: String(learned.length) })}
          </span>
          {learned.length === 0 ? (
            <p className="t-sans-14 text-foreground/70">{t('en', 'agentctx.learnedEmpty')}</p>
          ) : (
            <ul className="flex flex-col divide-y divide-border">
              {learned.map((entry) => (
                <LearnedRow key={entry.id} ticketId={ticketId} entry={entry} canManage={canManage} />
              ))}
            </ul>
          )}
        </div>

        {imported.length > 0 && (
          <details className="t-sans-14 text-foreground">
            <summary className="cursor-pointer text-foreground/70">
              {t('en', 'agentctx.imported', { n: String(imported.length) })}
            </summary>
            <ul className="mt-2 flex list-disc flex-col gap-1 pl-5">
              {imported.map((title) => (
                <li key={title}>{title}</li>
              ))}
            </ul>
          </details>
        )}
      </Card>
    </section>
  )
}

function LearnedRow({ ticketId, entry, canManage }: { ticketId: string; entry: UnitKnowledgeView; canManage: boolean }) {
  const qc = useQueryClient()
  const [mode, setMode] = useState<'read' | 'edit' | 'delete'>('read')
  const [question, setQuestion] = useState(entry.question)
  const [answer, setAnswer] = useState(entry.answer)

  const refresh = () => void qc.invalidateQueries({ queryKey: agentContextKey(ticketId) })

  const update = useMutation({
    mutationFn: async () =>
      (
        await updateUnitKnowledge({
          path: { knowledge_id: entry.id },
          body: { question: question.trim(), answer: answer.trim() },
          throwOnError: true,
        })
      ).data,
    onSuccess: () => {
      setMode('read')
      refresh()
    },
  })

  const remove = useMutation({
    mutationFn: async () => (await deleteUnitKnowledge({ path: { knowledge_id: entry.id }, throwOnError: true })).data,
    onSuccess: () => {
      setMode('read')
      refresh()
    },
  })

  const meta = [entry.answered_by_name, entry.created_at ? formatWhen(entry.created_at) : null]
    .filter(Boolean)
    .join(' · ')

  if (mode === 'edit') {
    function onSubmit(e: FormEvent) {
      e.preventDefault()
      update.mutate()
    }
    return (
      <li className="py-3">
        <form onSubmit={onSubmit} className="flex flex-col gap-3">
          <label className="flex flex-col gap-1">
            <span className="t-sans-12 text-foreground/70">{t('en', 'agentctx.learn.question')}</span>
            <Input value={question} maxLength={300} onChange={(e) => setQuestion(e.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="t-sans-12 text-foreground/70">{t('en', 'agentctx.learn.answer')}</span>
            <textarea
              className={textareaClass}
              rows={3}
              maxLength={1000}
              value={answer}
              onChange={(e) => setAnswer(e.target.value)}
            />
          </label>
          {update.isError && (
            <p className="t-sans-14 text-foreground">{errorMessage(update.error, t('en', 'error.generic'))}</p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button
              type="submit"
              variant="primary"
              loading={update.isPending}
              disabled={!question.trim() || !answer.trim()}
            >
              {t('en', 'agentctx.save')}
            </Button>
            <Button variant="secondary" onClick={() => setMode('read')} disabled={update.isPending}>
              {t('en', 'agentctx.cancel')}
            </Button>
          </div>
        </form>
      </li>
    )
  }

  return (
    <li className="flex flex-col gap-2 py-3">
      <div className="flex gap-3">
        <span aria-hidden className="mt-2 size-2 shrink-0 rounded-full bg-accent" />
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <p className="t-sans-14 font-medium text-foreground">{entry.question}</p>
          <p className="t-sans-14 whitespace-pre-wrap text-foreground">{entry.answer}</p>
          <span className="t-mono-12 text-foreground/70">{meta}</span>
        </div>
      </div>

      {canManage && mode === 'read' && (
        <div className="ml-5 flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => setMode('edit')}>
            {t('en', 'agentctx.learn.edit')}
          </Button>
          <Button variant="secondary" onClick={() => setMode('delete')}>
            {t('en', 'agentctx.learn.delete')}
          </Button>
        </div>
      )}

      {canManage && mode === 'delete' && (
        <div className="ml-5 flex flex-col gap-2">
          <p className="t-sans-14 text-foreground">{t('en', 'agentctx.learn.deleteConfirm')}</p>
          {remove.isError && (
            <p className="t-sans-14 text-foreground">{errorMessage(remove.error, t('en', 'error.generic'))}</p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" loading={remove.isPending} onClick={() => remove.mutate()}>
              {t('en', 'agentctx.learn.delete')}
            </Button>
            <Button variant="secondary" onClick={() => setMode('read')} disabled={remove.isPending}>
              {t('en', 'agentctx.learn.keep')}
            </Button>
          </div>
        </div>
      )}
    </li>
  )
}

function formatWhen(iso: string): string {
  return new Date(iso).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}
