import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { resolveCopilotWidget, runTicketCopilotAction, sendTicketMessage } from '@/client/sdk.gen'
import type { AppliedAction, CopilotState, Widget, WidgetAction } from '@/client/types.gen'
import { ticketKeys } from '@/features/board/queries'
import { errorMessage } from '@/lib/api'
import { type StringKey, t } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { copilotQuery, staffCallKeys, teamLabel } from './staffCallQueries'

const LANG = 'en'
/** Applied actions kept in view; the list is a receipt for this conversation, not a log. */
const DONE_LIMIT = 5

const KIND_TONE: Record<Widget['kind'], 'info' | 'neutral' | 'warn' | 'ok'> = {
  say_this: 'info',
  fact: 'neutral',
  heads_up: 'warn',
  action: 'ok',
}

const KIND_KEY: Record<Widget['kind'], StringKey> = {
  say_this: 'copilot.kind.say_this',
  fact: 'copilot.kind.fact',
  heads_up: 'copilot.kind.heads_up',
  action: 'copilot.kind.action',
}

const OUTCOME_KEY: Record<AppliedAction['outcome'], StringKey> = {
  said: 'copilot.done.said',
  sent: 'copilot.done.sent',
  applied: 'copilot.done.applied',
}

function confirmText(action: WidgetAction): string {
  const team = teamLabel(action.team)
  return action.id === 'ping_team'
    ? t(LANG, 'copilot.confirm.ping_team', { team })
    : t(LANG, 'copilot.confirm.create_task', { team })
}

/**
 * The specialist's copilot for a conversation they own, chat or call. Only the current widgets are shown (each
 * live event replaces the set) plus a short "Done" receipt of what was said, sent or applied. Sticky so it stays
 * in view while the transcript scrolls; on narrow screens it folds down to the top widget.
 */
export function CopilotPanel({ ticketId }: { ticketId: string }) {
  const qc = useQueryClient()
  const { data, error } = useQuery(copilotQuery(ticketId))
  const [expanded, setExpanded] = useState(false)
  const [confirming, setConfirming] = useState<string | null>(null)

  const refetch = () => qc.invalidateQueries({ queryKey: staffCallKeys.copilot(ticketId) })
  const fail = (err: unknown) => toast.error(errorMessage(err, t(LANG, 'error.generic')))

  const resolve = useMutation({
    mutationFn: async (vars: { widget: Widget; outcome: 'said' | 'sent' | 'dismissed' }) => {
      if (vars.outcome === 'sent') {
        await sendTicketMessage({ path: { ticket_id: ticketId }, body: { text: vars.widget.body }, throwOnError: true })
        void qc.invalidateQueries({ queryKey: ticketKeys.conversation(ticketId) })
      }
      return (
        await resolveCopilotWidget({
          path: { ticket_id: ticketId, widget_id: vars.widget.id },
          body: { outcome: vars.outcome },
          throwOnError: true,
        })
      ).data
    },
    onSuccess: (state: CopilotState) => qc.setQueryData(staffCallKeys.copilot(ticketId), state),
    onError: (err) => {
      fail(err)
      void refetch()
    },
  })

  const runAction = useMutation({
    mutationFn: async (widget: Widget) =>
      (await runTicketCopilotAction({ path: { ticket_id: ticketId, widget_id: widget.id }, throwOnError: true })).data,
    onSuccess: () => {
      setConfirming(null)
      void refetch()
    },
    onError: (err) => {
      setConfirming(null)
      fail(err)
      void refetch()
    },
  })

  const widgets = data?.widgets ?? []
  // The server returns applied items newest first.
  const done = (data?.applied ?? []).slice(0, DONE_LIMIT)
  const hiddenCount = Math.max(0, widgets.length - 1)

  return (
    <section
      aria-label={t(LANG, 'copilot.title')}
      className="sticky top-0 z-20 -mx-1 flex max-h-[45vh] flex-col gap-3 overflow-y-auto rounded-card bg-accent p-4 text-accent-foreground shadow-sm"
    >
      <header className="flex items-center justify-between gap-3">
        <h2 className="t-mono-12uc">{t(LANG, 'copilot.title')}</h2>
        {hiddenCount > 0 || done.length > 0 ? (
          <button
            type="button"
            aria-expanded={expanded}
            onClick={() => setExpanded((open) => !open)}
            className="t-mono-12uc underline-offset-4 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none lg:hidden"
          >
            {expanded ? t(LANG, 'copilot.collapse') : t(LANG, 'copilot.expand')}
          </button>
        ) : null}
      </header>

      {error && !data ? <p className="t-sans-14">{t(LANG, 'copilot.error')}</p> : null}
      {!error && !data ? <p className="t-sans-12">{t(LANG, 'copilot.loading')}</p> : null}
      {data && widgets.length === 0 ? <p className="t-sans-12">{t(LANG, 'copilot.empty')}</p> : null}

      <ul aria-live="polite" className="flex flex-col gap-3">
        {widgets.map((w, index) => {
          const pending = resolve.isPending && resolve.variables?.widget.id === w.id
          const pendingRun = runAction.isPending && runAction.variables?.id === w.id
          return (
            <li
              key={w.id}
              className={cn(
                'flex flex-col gap-2 border-t border-current/20 pt-3 first:border-t-0 first:pt-0',
                index > 0 && !expanded && 'hidden lg:flex',
              )}
            >
              <div className="flex items-center gap-2">
                <Chip tone={KIND_TONE[w.kind]}>{t(LANG, KIND_KEY[w.kind])}</Chip>
              </div>
              <p className="t-sans-14 font-medium">{w.title}</p>
              <p className="t-sans-14">{w.body}</p>
              <p className="t-sans-12 opacity-80">{[w.reason, w.source].filter(Boolean).join(' · ')}</p>

              <div className="flex flex-wrap items-center gap-2">
                {w.kind === 'say_this' ? (
                  <>
                    <Button
                      variant="secondary"
                      disabled={pending}
                      onClick={() => resolve.mutate({ widget: w, outcome: 'said' })}
                    >
                      {t(LANG, 'copilot.said')}
                    </Button>
                    <Button
                      variant="primary"
                      loading={pending && resolve.variables?.outcome === 'sent'}
                      disabled={pending}
                      onClick={() => resolve.mutate({ widget: w, outcome: 'sent' })}
                    >
                      {t(LANG, 'copilot.sendText')}
                    </Button>
                  </>
                ) : null}

                {w.action && confirming !== w.id ? (
                  <Button variant="primary" onClick={() => setConfirming(w.id)}>
                    {w.action.label}
                  </Button>
                ) : null}

                <button
                  type="button"
                  disabled={pending}
                  onClick={() => resolve.mutate({ widget: w, outcome: 'dismissed' })}
                  className="t-sans-12 min-h-8 underline underline-offset-4 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                >
                  {t(LANG, 'copilot.dismiss')}
                </button>
              </div>

              {w.action && confirming === w.id ? (
                <div className="flex flex-wrap items-center gap-2">
                  <p className="t-sans-14">{confirmText(w.action)}</p>
                  <Button variant="primary" loading={pendingRun} onClick={() => runAction.mutate(w)}>
                    {t(LANG, 'copilot.confirm')}
                  </Button>
                  <Button variant="secondary" onClick={() => setConfirming(null)}>
                    {t(LANG, 'copilot.cancel')}
                  </Button>
                </div>
              ) : null}
            </li>
          )
        })}
      </ul>

      {done.length > 0 ? (
        <div className={cn('flex flex-col gap-1.5 border-t border-current/20 pt-3', !expanded && 'hidden lg:flex')}>
          <h3 className="t-mono-12uc">{t(LANG, 'copilot.done')}</h3>
          <ul className="flex flex-col gap-1">
            {done.map((item) => (
              <li key={item.id} className="t-sans-12">
                <span className="font-medium">{t(LANG, OUTCOME_KEY[item.outcome])}</span> · {item.label}
                {item.result ? ` — ${item.result}` : ''}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  )
}
