import { useMutation, useQuery, useQueryClient, type UseMutationResult } from '@tanstack/react-query'
import {
  confirmTicketClose,
  listStaff,
  placeUnitHold,
  rejectTicketClose,
  simulateFieldReply,
  updateTask,
  updateTicket,
} from '@/client/sdk.gen'
import type { Priority, StaffOut, TaskPatchIn, TicketDetail, TicketStatus } from '@/client/types.gen'
import { leadTask } from './labels'
import { staffKeys, ticketKeys } from './queries'

/** What a case panel can do: staff choices and the mutations, each with its own variables. */
export interface CaseActions {
  /** Field workers who can take the lead task. */
  candidates: StaffOut[]
  /** Field workers of one team, for a task's own assignee picker. */
  candidatesFor: (team: string) => StaffOut[]
  assign: UseMutationResult<unknown, Error, string>
  confirm: UseMutationResult<unknown, Error, string>
  reject: UseMutationResult<unknown, Error, string>
  setPrio: UseMutationResult<unknown, Error, { priority: Priority; reason: string }>
  fieldReply: UseMutationResult<unknown, Error, { kind: 'fixed' | 'cannot_fix'; note: string }>
  setStatus: UseMutationResult<unknown, Error, TicketStatus>
  /** Task edits report their own errors inside the task row, so they stay out of `errors`. */
  editTask: UseMutationResult<unknown, Error, { taskId: string; body: TaskPatchIn }>
  busy: boolean
  errors: Error[]
}

/** Staff mutations for one case. Each panel passes its own inputs, so drafts stay local to the panel. */
export function useCaseActions(ticket: TicketDetail): CaseActions {
  const qc = useQueryClient()
  const refresh = () => qc.invalidateQueries({ queryKey: ticketKeys.all })
  const staff = useQuery({
    queryKey: staffKeys.list(),
    queryFn: async () => (await listStaff({ throwOnError: true })).data,
    retry: false,
  })
  // The fix task decides who may be assigned: the first open task, else the case team.
  const leadTeam = leadTask(ticket.tasks)?.team ?? ticket.team
  const candidatesFor = (team: string) => (staff.data ?? []).filter((u) => u.role === 'field' && u.team === team)
  const candidates = candidatesFor(leadTeam)

  const assign = useMutation({
    mutationFn: async (assigneeId: string) =>
      (
        await updateTicket({
          path: { ticket_id: ticket.id },
          body: { assignee_user_id: assigneeId },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })
  const confirm = useMutation({
    mutationFn: async (resolutionNote: string) =>
      (
        await confirmTicketClose({
          path: { ticket_id: ticket.id },
          body: { resolution_note: resolutionNote },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })
  const reject = useMutation({
    mutationFn: async (reason: string) =>
      (await rejectTicketClose({ path: { ticket_id: ticket.id }, body: { reason }, throwOnError: true })).data,
    onSuccess: refresh,
  })
  const setPrio = useMutation({
    mutationFn: async ({ priority, reason }: { priority: Priority; reason: string }) =>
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
    mutationFn: async ({ kind, note }: { kind: 'fixed' | 'cannot_fix'; note: string }) =>
      (
        await simulateFieldReply({
          path: { ticket_id: ticket.id },
          body: { kind, note },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })

  const setStatus = useMutation({
    mutationFn: async (status: TicketStatus) =>
      (await updateTicket({ path: { ticket_id: ticket.id }, body: { status }, throwOnError: true })).data,
    onSuccess: refresh,
  })
  const editTask = useMutation({
    mutationFn: async ({ taskId, body }: { taskId: string; body: TaskPatchIn }) =>
      (
        await updateTask({
          path: { ticket_id: ticket.id, task_id: taskId },
          body,
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })

  // Priority, status and task edits show their errors beside their own controls.
  const all = [assign, confirm, reject, setPrio, fieldReply, setStatus]
  const shared = [assign, confirm, reject, fieldReply]
  return {
    candidates,
    candidatesFor,
    setStatus,
    editTask,
    assign,
    confirm,
    reject,
    setPrio,
    fieldReply,
    busy: [...all, editTask].some((m) => m.isPending),
    errors: shared.filter((m) => m.isError).map((m) => m.error),
  }
}

/** Blocks the ticket's unit and opens its fix ticket: the `propose` hold a specialist confirms with one click. */
export function useBlockUnit(ticket: TicketDetail) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () => {
      const unitId = ticket.unit_ids?.[0]
      if (!unitId) throw new Error('This ticket has no unit')
      return (
        await placeUnitHold({
          body: { ticket_id: ticket.id, unit_id: unitId, kind: 'defect', reason: ticket.title },
          throwOnError: true,
        })
      ).data
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ticketKeys.all }),
  })
}
