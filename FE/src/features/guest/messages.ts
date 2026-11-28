import type { ChatMessage } from '@/client/types.gen'

/** A message as shown in the log. `local` is set only on the guest's own optimistic bubbles. */
export type ChatItem = ChatMessage & { local?: 'sending' | 'failed' }

/** Union by id (later entry wins), ordered by time. Socket and POST copies of one message collapse here. */
export function mergeMessages(...lists: ChatItem[][]): ChatItem[] {
  const byId = new Map<string, ChatItem>()
  for (const list of lists) for (const item of list) byId.set(item.id, item)
  return [...byId.values()].sort((a, b) => Date.parse(a.at) - Date.parse(b.at))
}

export function newLocalId(): string {
  return `local-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}
