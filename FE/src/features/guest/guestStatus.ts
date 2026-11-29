import type { GuestTicket } from '@/client/types.gen'
import type { ChipTone } from '@/components/ui/chip'
import type { StringKey } from '@/lib/i18n'

type GuestStatus = GuestTicket['status']

export const guestStatusTone: Record<GuestStatus, ChipTone> = {
  open: 'neutral',
  in_progress: 'info',
  waiting: 'info',
  resolved: 'ok',
}

export const guestStatusKey: Record<GuestStatus, StringKey> = {
  open: 'guest.status.open',
  in_progress: 'guest.status.in_progress',
  waiting: 'guest.status.waiting',
  resolved: 'guest.status.resolved',
}
