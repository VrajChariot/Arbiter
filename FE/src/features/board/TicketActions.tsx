import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import type { CaseActions } from './caseActions'

const inputClass = 't-sans-14 rounded-card border border-border bg-background p-2 text-foreground'

/** Failed mutations, as plain sentences. Renders nothing when there are none. */
export function ActionErrors({ errors, lang }: { errors: unknown[]; lang: Lang }) {
  if (errors.length === 0) return null
  return (
    <div role="alert" className="t-sans-14 flex flex-col gap-1 rounded-card bg-card p-3">
      {errors.map((error, index) => (
        <p key={index}>{errorMessage(error, t(lang, 'error.generic'))}</p>
      ))}
    </div>
  )
}

/** Simulated field-worker reply, shown inside the rail's collapsed "Demo tools". */
export function DemoReply({ lang, actions }: { lang: Lang; actions: CaseActions }) {
  const [note, setNote] = useState('')
  return (
    <div className="flex flex-col gap-3">
      <label className="t-sans-14 flex flex-col gap-1.5">
        <span className="text-foreground/70">{t(lang, 'field.note')}</span>
        <input value={note} onChange={(e) => setNote(e.target.value)} className={inputClass} />
      </label>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="secondary"
          disabled={actions.busy}
          onClick={() => actions.fieldReply.mutate({ kind: 'fixed', note })}
        >
          {t(lang, 'field.fixed')}
        </Button>
        <Button
          variant="secondary"
          disabled={actions.busy}
          onClick={() => actions.fieldReply.mutate({ kind: 'cannot_fix', note })}
        >
          {t(lang, 'field.cannotFix')}
        </Button>
      </div>
    </div>
  )
}
