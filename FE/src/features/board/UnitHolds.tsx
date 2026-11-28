import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { proposeHoldRelease, releaseUnitHold } from '@/client/sdk.gen'
import type { TicketDetail } from '@/client/types.gen'
import { useMe } from '@/features/auth/useMe'
import { t, type Lang } from '@/lib/i18n'
import { exactTime, humanize } from './format'
import { ticketKeys } from './queries'

type Hold = TicketDetail['unit_holds'][number]

export function UnitHolds({ holds, lang }: { holds: Hold[]; lang: Lang }) {
  const me = useMe().data
  const queryClient = useQueryClient()
  const [notes, setNotes] = useState<Record<string, string>>({})
  const refresh = () => queryClient.invalidateQueries({ queryKey: ticketKeys.all })

  const propose = useMutation({
    mutationFn: async (holdId: string) =>
      (await proposeHoldRelease({ path: { hold_id: holdId }, throwOnError: true })).data,
    onSuccess: refresh,
  })
  const release = useMutation({
    mutationFn: async (holdId: string) =>
      (
        await releaseUnitHold({
          path: { hold_id: holdId },
          body: { note: (notes[holdId] ?? '').trim() },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })

  const canRelease = me?.role === 'manager' || me?.team === 'property_management'

  return (
    <div className="flex flex-col gap-4">
      {holds.map((h) => (
        <div key={h.id} className="flex flex-col gap-2 rounded-xl border border-border bg-card p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium">{h.reason}</span>
            <div className="flex flex-wrap gap-1.5">
              <Chip tone="neutral">{humanize(h.kind)}</Chip>
              {h.status === 'release_proposed' && (
                <Chip tone="warn">{t(lang, 'board.holdProposed')}</Chip>
              )}
            </div>
          </div>
          {h.status === 'released' && h.released_at && (
            <p className="t-sans-12 text-foreground/70">
              {t(lang, 'board.holdReleasedAt', { when: exactTime(h.released_at, lang) })}
            </p>
          )}
          {h.status !== 'released' &&
            (canRelease ? (
              <div className="flex flex-col gap-2">
                <label className="t-sans-12 text-foreground/70" htmlFor={`hold-note-${h.id}`}>
                  {t(lang, 'board.holdNote')}
                </label>
                <textarea
                  id={`hold-note-${h.id}`}
                  rows={2}
                  value={notes[h.id] ?? ''}
                  onChange={(e) => setNotes((prev) => ({ ...prev, [h.id]: e.target.value }))}
                  className="t-sans-14 rounded-md border border-border bg-background p-2 text-foreground"
                />
                <Button
                  type="button"
                  disabled={!(notes[h.id] ?? '').trim() || release.isPending}
                  onClick={() => release.mutate(h.id)}
                >
                  {t(lang, 'board.holdRelease')}
                </Button>
                {release.isError && <p role="alert" className="t-sans-12">{t(lang, 'board.holdBlocked')}</p>}
              </div>
            ) : (
              <div className="flex flex-col gap-2">
                <p className="t-sans-12 text-foreground/70">{t(lang, 'board.holdNotAllowed')}</p>
                <Button
                  type="button"
                  disabled={h.status === 'release_proposed' || propose.isPending}
                  onClick={() => propose.mutate(h.id)}
                >
                  {t(lang, 'board.holdPropose')}
                </Button>
              </div>
            ))}
        </div>
      ))}
    </div>
  )
}
