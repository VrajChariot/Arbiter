import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import {
  confirmTicketClose,
  listStaff,
  rejectTicketClose,
  simulateFieldReply,
  updateTicket,
} from '@/client/sdk.gen'
import type { Priority, TicketDetail } from '@/client/types.gen'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import { staffKeys, ticketKeys } from './queries'

const PRIORITIES: Priority[] = ['low', 'medium', 'high', 'urgent']

/** Staff actions for one ticket: close review, priority override, simulated employee reply. */
export function TicketActions({ ticket, lang }: { ticket: TicketDetail; lang: Lang }) {
  const qc = useQueryClient()
  const [reason, setReason] = useState('')
  const [note, setNote] = useState('')
  const [priority, setPriority] = useState<Priority>(ticket.priority)

  const refresh = () => qc.invalidateQueries({ queryKey: ticketKeys.all })
  const [assignee, setAssignee] = useState('')
  const staff = useQuery({
    queryKey: staffKeys.list(),
    queryFn: async () => (await listStaff({ throwOnError: true })).data,
    retry: false,
  })
  // The fix task decides who may be assigned: the first open task, else the case team.
  const leadTeam = ticket.tasks.find((t) => t.status !== 'done' && t.status !== 'cancelled')?.team ?? ticket.team
  const candidates = (staff.data ?? []).filter((u) => u.role === 'field' && u.team === leadTeam)
  const assign = useMutation({
    mutationFn: async () =>
      (
        await updateTicket({
          path: { ticket_id: ticket.id },
          body: { assignee_user_id: assignee },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })

  const confirm = useMutation({
    mutationFn: async () =>
      (
        await confirmTicketClose({
          path: { ticket_id: ticket.id },
          body: { resolution_note: note },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })
  const reject = useMutation({
    mutationFn: async () =>
      (
        await rejectTicketClose({ path: { ticket_id: ticket.id }, body: { reason }, throwOnError: true })
      ).data,
    onSuccess: refresh,
  })
  const setPrio = useMutation({
    mutationFn: async () =>
      (
        await updateTicket({
          path: { ticket_id: ticket.id },
          body: { priority, priority_reason: reason },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })
  const fieldReply = useMutation({
    mutationFn: async (kind: 'fixed' | 'cannot_fix') =>
      (
        await simulateFieldReply({
          path: { ticket_id: ticket.id },
          body: { kind, note },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })

  const errors = [confirm, reject, setPrio, fieldReply, assign].filter((m) => m.isError)
  const busy =
    confirm.isPending || reject.isPending || setPrio.isPending || fieldReply.isPending || assign.isPending

  return (
    <div className="flex flex-col gap-4">
      {ticket.status === 'close_proposed' && (
        <div className="flex flex-col gap-2 rounded-card border border-border bg-card p-3.5">
          <span className="t-sans-12uc text-foreground/70">{t(lang, 'actions.closeReview')}</span>
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder={t(lang, 'actions.rejectReason')}
            className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
          />
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" disabled={busy || !reason.trim()} onClick={() => reject.mutate()}>
              {t(lang, 'actions.reject')}
            </Button>
          </div>
          <input
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder={t(lang, 'actions.resolutionNote')}
            className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
          />
          <Button variant="primary" disabled={busy || !note.trim()} onClick={() => confirm.mutate()}>
            {t(lang, 'actions.confirm')}
          </Button>
        </div>
      )}

      <div className="flex flex-col gap-2 rounded-card border border-border bg-card p-3.5">
        <span className="t-sans-12uc text-foreground/70">{t(lang, 'actions.assignee')}</span>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={assignee}
            onChange={(e) => setAssignee(e.target.value)}
            aria-label={t(lang, 'actions.assignee')}
            className="t-sans-14 min-w-0 flex-1 rounded-card border border-border bg-background p-2 text-foreground"
          >
            <option value="">{t(lang, 'actions.assigneePick')}</option>
            {candidates.map((u) => (
              <option key={u.id} value={u.id}>
                {u.name}
              </option>
            ))}
          </select>
          <Button variant="secondary" disabled={busy || !assignee} onClick={() => assign.mutate()}>
            {t(lang, 'actions.assign')}
          </Button>
        </div>
        {candidates.length === 0 && staff.isSuccess && (
          <p className="t-sans-12 text-foreground/70">{t(lang, 'actions.noAssignees')}</p>
        )}
      </div>

      <div className="flex flex-col gap-2 rounded-card border border-border bg-card p-3.5">
        <span className="t-sans-12uc text-foreground/70">{t(lang, 'actions.priority')}</span>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={priority}
            onChange={(e) => setPriority(e.target.value as Priority)}
            className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
          >
            {PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {t(lang, `priority.${p}`)}
              </option>
            ))}
          </select>
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder={t(lang, 'actions.priorityReason')}
            className="t-sans-14 min-w-0 flex-1 rounded-card border border-border bg-background p-2 text-foreground"
          />
          <Button variant="secondary" disabled={busy || !reason.trim()} onClick={() => setPrio.mutate()}>
            {t(lang, 'actions.setPriority')}
          </Button>
        </div>
      </div>

      <div className="flex flex-col gap-2 rounded-card border border-border bg-card p-3.5">
        <span className="t-sans-12uc text-foreground/70">{t(lang, 'actions.simulateReply')}</span>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" disabled={busy} onClick={() => fieldReply.mutate('fixed')}>
            {t(lang, 'field.fixed')}
          </Button>
          <Button variant="secondary" disabled={busy} onClick={() => fieldReply.mutate('cannot_fix')}>
            {t(lang, 'field.cannotFix')}
          </Button>
        </div>
      </div>

      {errors.map((m, i) => (
        <p key={i} role="alert" className="t-sans-14">
          {errorMessage(m.error, t(lang, 'error.generic'))}
        </p>
      ))}
    </div>
  )
}
