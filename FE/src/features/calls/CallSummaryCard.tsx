import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Card } from '@/components/ui/card'
import { Chip } from '@/components/ui/chip'
import { t } from '@/lib/i18n'
import { roleLabel, summaryQuery, teamLabel } from './staffCallQueries'

const LANG = 'en'

/** Post-call summary, outcome, follow-ups and transcript. Refetched when the server sends `call_summary`. */
export function CallSummaryCard({ callId }: { callId: string }) {
  const { data, error } = useQuery(summaryQuery(callId))
  const [transcriptOpen, setTranscriptOpen] = useState(false)

  if (error && !data) {
    return (
      <Card>
        <p className="t-sans-14">{t(LANG, 'callSummary.error')}</p>
      </Card>
    )
  }

  if (!data?.summary) {
    return (
      <Card>
        <p className="t-sans-14">{t(LANG, 'callSummary.pending')}</p>
      </Card>
    )
  }

  const followUps = data.follow_ups ?? []
  const transcript = data.transcript ?? []

  return (
    <Card aria-label={t(LANG, 'callSummary.title')} className="flex flex-col gap-4">
      <h2 className="t-mono-12uc">{t(LANG, 'callSummary.title')}</h2>
      <p className="t-sans-14">{data.summary}</p>

      {data.outcome ? (
        <div className="flex flex-col gap-1">
          <h3 className="t-mono-12uc">{t(LANG, 'callSummary.outcome')}</h3>
          <p className="t-sans-14">{data.outcome}</p>
        </div>
      ) : null}

      <div className="flex flex-col gap-2">
        <h3 className="t-mono-12uc">{t(LANG, 'callSummary.followUps')}</h3>
        {followUps.length === 0 ? <p className="t-sans-12">{t(LANG, 'callSummary.none')}</p> : null}
        {followUps.map((follow, index) => (
          <div key={`${follow.team}-${index}`} className="flex flex-col gap-1 border-t border-border pt-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="t-sans-14 font-medium">{teamLabel(follow.team)}</span>
              {follow.pinged ? <Chip tone="ok">{t(LANG, 'callSummary.pinged')}</Chip> : null}
              {follow.needs_call || follow.task_id ? (
                <Chip tone="info">{t(LANG, 'callSummary.callRequested')}</Chip>
              ) : null}
            </div>
            <p className="t-sans-12">{follow.reason}</p>
          </div>
        ))}
      </div>

      <div className="flex flex-col gap-2">
        <button
          type="button"
          aria-expanded={transcriptOpen}
          onClick={() => setTranscriptOpen((open) => !open)}
          className="t-mono-12uc self-start"
        >
          {transcriptOpen ? t(LANG, 'callSummary.hideTranscript') : t(LANG, 'callSummary.showTranscript')}
        </button>
        {transcriptOpen ? (
          <ol className="flex flex-col gap-2">
            {transcript.map((line, index) => (
              <li key={`${line.at}-${index}`} className="flex flex-col gap-0.5">
                <span className="t-sans-12 opacity-80">
                  {line.by_name ?? roleLabel(line.role)} · {new Date(line.at).toLocaleTimeString(LANG, { hour: '2-digit', minute: '2-digit' })}
                </span>
                <span className="t-sans-14">{line.text}</span>
              </li>
            ))}
          </ol>
        ) : null}
      </div>
    </Card>
  )
}
