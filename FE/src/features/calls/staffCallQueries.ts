import type { QueryClient } from '@tanstack/react-query'
import { getCallSummary, getTicketCall, getTicketCopilot } from '@/client/sdk.gen'
import type { CopilotState, Widget } from '@/client/types.gen'
import { type StringKey, t } from '@/lib/i18n'

/** Ticket call views share the `['calls','ticket']` prefix so one invalidation refreshes all of them. */
export const staffCallKeys = {
  ticketCall: (ticketId: string) => ['calls', 'ticket', ticketId] as const,
  copilot: (ticketId: string) => ['calls', 'copilot', ticketId] as const,
  summary: (callId: string) => ['calls', 'summary', callId] as const,
}

export function ticketCallQuery(ticketId: string) {
  return {
    queryKey: staffCallKeys.ticketCall(ticketId),
    queryFn: async () => (await getTicketCall({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    retry: false,
  }
}

export function copilotQuery(ticketId: string) {
  return {
    queryKey: staffCallKeys.copilot(ticketId),
    queryFn: async () => (await getTicketCopilot({ path: { ticket_id: ticketId }, throwOnError: true })).data,
    retry: false,
  }
}

export function summaryQuery(callId: string) {
  return {
    queryKey: staffCallKeys.summary(callId),
    queryFn: async () => (await getCallSummary({ path: { call_id: callId }, throwOnError: true })).data,
    retry: false,
  }
}

/** A `call` event changed some call's state: refresh every ticket's call view. */
export function invalidateTicketCalls(qc: QueryClient): void {
  void qc.invalidateQueries({ queryKey: ['calls', 'ticket'] })
}

/** A `copilot` event replaces the widget set outright; applied actions only change through the server, so refetch them when nothing is cached yet. */
export function applyCopilotEvent(qc: QueryClient, ticketId: string, widgets: Widget[]): void {
  const key = staffCallKeys.copilot(ticketId)
  const current = qc.getQueryData<CopilotState>(key)
  if (current) qc.setQueryData<CopilotState>(key, { ...current, widgets })
  else void qc.invalidateQueries({ queryKey: key })
}

/** A `call_summary` event: the summary is stored, so refetch it and the ticket call view (`summary_ready`). Idempotent. */
export function applySummaryReady(qc: QueryClient, callId: string): void {
  void qc.invalidateQueries({ queryKey: staffCallKeys.summary(callId) })
  invalidateTicketCalls(qc)
}

const TEAM_LABEL_KEYS: Record<string, StringKey> = {
  guest_comms: 'team.guest_comms',
  guest_experience: 'team.guest_experience',
  central_ops: 'team.central_ops',
  property_management: 'team.property_management',
  maintenance: 'team.maintenance',
  cleaning: 'team.cleaning',
}

const ROLE_LABEL_KEYS: Record<string, StringKey> = {
  guest: 'ticket.role.guest',
  agent: 'ticket.role.agent',
  human: 'ticket.role.human',
  system: 'ticket.role.system',
}

/** Team key from the server, shown as its staff label; unknown keys pass through unchanged. */
export function teamLabel(team: string): string {
  const key = TEAM_LABEL_KEYS[team]
  return key ? t('en', key) : team
}

export function roleLabel(role: string): string {
  const key = ROLE_LABEL_KEYS[role]
  return key ? t('en', key) : role
}
