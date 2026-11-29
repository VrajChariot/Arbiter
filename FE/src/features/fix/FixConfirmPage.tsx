import { useState } from 'react'
import { useParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { confirmFix, getFixRequest, reportFixPending } from '@/client/sdk.gen'
import type { FixRequestView } from '@/client/types.gen'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { browserLang, t, type Lang } from '@/lib/i18n'

const textareaClass = 't-sans-14 rounded-card border border-border bg-background p-3 text-foreground'

/** Public page a property manager opens from the fix email. No login, token-guarded like `/f/:token`. */
export function FixConfirmPage() {
  const { token = '' } = useParams()
  const lang = browserLang()
  const qc = useQueryClient()
  const [note, setNote] = useState('')
  const [needNote, setNeedNote] = useState(false)
  const [outcome, setOutcome] = useState<'confirmed' | 'pending' | null>(null)

  const request = useQuery({
    queryKey: ['fix', token],
    queryFn: async () => (await getFixRequest({ path: { token }, throwOnError: true })).data,
    retry: false,
  })

  const confirm = useMutation({
    mutationFn: async () =>
      (await confirmFix({ path: { token }, body: { note: note.trim() }, throwOnError: true })).data,
    onSuccess: () => {
      setOutcome('confirmed')
      void qc.invalidateQueries({ queryKey: ['fix', token] })
    },
  })

  const notYet = useMutation({
    mutationFn: async () =>
      (await reportFixPending({ path: { token }, body: { note: note.trim() }, throwOnError: true })).data,
    onSuccess: () => setOutcome('pending'),
  })

  const busy = confirm.isPending || notYet.isPending
  const failed = confirm.isError || notYet.isError

  function onNote(value: string) {
    setNote(value)
    if (value.trim()) setNeedNote(false)
  }

  function submitWith(action: () => void) {
    if (note.trim()) {
      action()
      return
    }
    setNeedNote(true)
  }

  return (
    <main className="mx-auto flex min-h-dvh max-w-md flex-col gap-5 p-5">
      {request.isPending && <FixSkeleton />}

      {request.isError && (
        <Card className="flex flex-col gap-3 p-5">
          <p className="t-sans-14 text-foreground">{t(lang, 'fix.page.invalid')}</p>
        </Card>
      )}

      {request.isSuccess && (
        <FixBody
          lang={lang}
          view={request.data}
          outcome={outcome}
          note={note}
          onNote={onNote}
          needNote={needNote}
          busy={busy}
          failed={failed}
          onConfirm={() => submitWith(() => confirm.mutate())}
          onNotYet={() => submitWith(() => notYet.mutate())}
        />
      )}
    </main>
  )
}

function FixBody({
  lang,
  view,
  outcome,
  note,
  onNote,
  needNote,
  busy,
  failed,
  onConfirm,
  onNotYet,
}: {
  lang: Lang
  view: FixRequestView
  outcome: 'confirmed' | 'pending' | null
  note: string
  onNote: (value: string) => void
  needNote: boolean
  busy: boolean
  failed: boolean
  onConfirm: () => void
  onNotYet: () => void
}) {
  const released = view.status === 'released' || outcome === 'confirmed'

  if (released) {
    return (
      <>
        <h1 className="t-display-40 text-foreground">{t(lang, 'fix.page.title', { unit: view.unit_name })}</h1>
        <Card className="flex flex-col gap-3 p-5">
          <p className="t-sans-14 text-foreground">{t(lang, 'fix.page.done', { unit: view.unit_name })}</p>
        </Card>
      </>
    )
  }

  return (
    <>
      <h1 className="t-display-40 text-foreground">{t(lang, 'fix.page.title', { unit: view.unit_name })}</h1>

      <Card className="flex flex-col gap-3 p-5">
        <p className="t-sans-14 text-foreground">{view.problem}</p>
        <p className="t-sans-12 text-foreground/70">{view.address}</p>
        <p className="t-sans-12 text-foreground/70">
          {t(lang, 'fix.offSale', { time: formatWhen(view.blocked_since, lang) })}
        </p>
        <p className="t-mono-12 text-foreground/70">ARB-{view.fix_ticket_number}</p>
      </Card>

      {outcome === 'pending' ? (
        <Card className="flex flex-col gap-3 p-5">
          <p className="t-sans-14 text-foreground">{t(lang, 'fix.page.pending')}</p>
        </Card>
      ) : (
        <form
          className="flex flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault()
            onConfirm()
          }}
        >
          <label className="flex flex-col gap-2">
            <span className="t-sans-14 text-foreground">{t(lang, 'fix.page.note')}</span>
            <textarea
              className={textareaClass}
              rows={4}
              maxLength={1000}
              value={note}
              aria-invalid={needNote || undefined}
              onChange={(e) => onNote(e.target.value)}
            />
          </label>
          {needNote && <p className="t-sans-12 text-foreground">{t(lang, 'fix.page.needNote')}</p>}
          {failed && <p className="t-sans-14 text-foreground">{t(lang, 'fix.page.error')}</p>}
          <div className="flex flex-col gap-3">
            <Button type="submit" variant="primary" disabled={busy}>
              {t(lang, 'fix.page.confirm')}
            </Button>
            <Button type="button" variant="secondary" onClick={onNotYet} disabled={busy}>
              {t(lang, 'fix.page.notYet')}
            </Button>
          </div>
        </form>
      )}
    </>
  )
}

function FixSkeleton() {
  return (
    <div className="flex flex-col gap-4" aria-busy="true">
      <Skeleton className="h-12 w-3/4" />
      <Skeleton className="h-32 w-full" />
      <Skeleton className="h-40 w-full" />
    </div>
  )
}

function formatWhen(iso: string, lang: Lang): string {
  return new Date(iso).toLocaleString(lang === 'de' ? 'de-DE' : 'en-GB', {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  })
}
