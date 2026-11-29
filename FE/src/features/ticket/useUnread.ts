import { useEffect, useState } from 'react'

import type { ConsoleMessage } from '@/client/types.gen'

const storageKey = (ticketId: string) => `arbiter.conversation-seen.${ticketId}`

function readSeen(ticketId: string): string | null {
  try {
    return window.localStorage.getItem(storageKey(ticketId))
  } catch {
    return null
  }
}

function writeSeen(ticketId: string, messageId: string) {
  try {
    window.localStorage.setItem(storageKey(ticketId), messageId)
  } catch {
    // Private mode or full storage: the badge just resets on reload.
  }
}

/**
 * How many conversation messages arrived since staff last had the Conversation tab open on this ticket.
 * While `active` the transcript counts as read. The first time a ticket is opened there is no history to
 * compare with, so everything already there counts as seen.
 */
export function useUnreadMessages(ticketId: string, messages: ConsoleMessage[] | undefined, active: boolean): number {
  const [seenId, setSeenId] = useState<string | null>(() => readSeen(ticketId))
  const latest = messages && messages.length > 0 ? messages[messages.length - 1].id : null

  // Adjusting state during render (not in an effect) avoids a frame where the badge shows for a message already on screen.
  if (latest !== null && seenId !== latest && (active || seenId === null)) setSeenId(latest)

  useEffect(() => {
    if (seenId !== null) writeSeen(ticketId, seenId)
  }, [ticketId, seenId])

  if (!messages || seenId === null) return 0
  const seenIndex = messages.findIndex((message) => message.id === seenId)
  if (seenIndex < 0) return 0
  // Notes to the agent are staff-only and system lines are not conversation: neither alerts.
  return messages.slice(seenIndex + 1).filter((message) => !message.private && message.role !== 'system').length
}
