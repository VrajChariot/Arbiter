import { useState } from 'react'
import { useParams } from 'react-router'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { StatusCard } from '@/components/status-card'
import { getFieldTask, replyFieldTask } from '@/client/sdk.gen'
import { errorMessage } from '@/lib/api'
import { t } from '@/lib/i18n'

/** Mobile-first task page for the field employee; reached from the emailed link. */
export function FieldTaskPage() {
  const { token = '' } = useParams()
  const [note, setNote] = useState('')
  const [done, setDone] = useState<string | null>(null)

  const task = useQuery({
    queryKey: ['field', token],
    queryFn: async () => (await getFieldTask({ path: { token }, throwOnError: true })).data,
    retry: false,
  })

  const reply = useMutation({
    mutationFn: async (kind: 'fixed' | 'cannot_fix') =>
      (await replyFieldTask({ path: { token }, body: { kind, note }, throwOnError: true })).data,
    onSuccess: (_data, kind) => setDone(kind),
  })

  if (task.isPending) return <StatusCard title={t('en', 'field.title')} role="status" />

  if (task.isError) {
    return (
      <StatusCard title={t('en', 'field.title')} role="alert">
        <p className="t-sans-14">{errorMessage(task.error, t('en', 'error.generic'))}</p>
      </StatusCard>
    )
  }

  const view = task.data
  if (done) {
    return (
      <StatusCard title={t('en', 'field.thanks')} role="status">
        <p className="t-sans-14">ARB-{view.ticket_number}</p>
      </StatusCard>
    )
  }

  if (view.finished) {
    return (
      <StatusCard title={t('en', 'field.title')} role="status">
        <p className="t-sans-14">{t('en', 'field.finished')}</p>
      </StatusCard>
    )
  }

  return (
    <main className="mx-auto flex min-h-dvh max-w-md flex-col gap-5 p-5">
      <header className="flex flex-col gap-1">
        <span className="t-mono-12uc text-foreground/70">ARB-{view.ticket_number}</span>
        <h1 className="t-display-20 text-balance">{view.task_title}</h1>
      </header>

      <section className="flex flex-col gap-3 rounded-card border border-border bg-card p-4">
        <Field label={t('en', 'field.what')} value={view.what} />
        {view.unit_names.length > 0 && (
          <Field label={t('en', 'field.where')} value={view.unit_names.join(', ')} />
        )}
        {view.address && <Field label={t('en', 'field.where')} value={view.address} />}
        {view.access_notes && <Field label={t('en', 'field.access')} value={view.access_notes} />}
        {view.guest_first_name && (
          <Field
            label={t('en', 'field.guest')}
            value={
              view.check_out
                ? `${view.guest_first_name} · ${t('en', 'field.checkout')} ${view.check_out}`
                : view.guest_first_name
            }
          />
        )}
      </section>

      <label className="flex flex-col gap-2">
        <span className="t-sans-14">{t('en', 'field.note')}</span>
        <textarea
          value={note}
          onChange={(e) => setNote(e.target.value)}
          rows={3}
          className="t-sans-14 rounded-card border border-border bg-background p-3 text-foreground"
        />
      </label>

      {reply.isError && (
        <p role="alert" className="t-sans-14">
          {errorMessage(reply.error, t('en', 'error.generic'))}
        </p>
      )}

      <div className="grid grid-cols-1 gap-3">
        <Button
          variant="primary"
          disabled={reply.isPending}
          onClick={() => reply.mutate('fixed')}
          className="w-full"
        >
          {t('en', 'field.fixed')}
        </Button>
        <Button
          variant="secondary"
          disabled={reply.isPending}
          onClick={() => reply.mutate('cannot_fix')}
          className="w-full"
        >
          {t('en', 'field.cannotFix')}
        </Button>
      </div>
    </main>
  )
}

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="t-sans-12uc text-foreground/70">{label}</span>
      <span className="t-sans-14 text-foreground">{value}</span>
    </div>
  )
}
