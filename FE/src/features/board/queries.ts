/** `ticketKeys.all` is the prefix for every ticket query; the staff socket invalidates it on each `ticket` push. */
export const ticketKeys = {
  all: ['tickets'] as const,
  list: () => ['tickets', 'list'] as const,
  load: () => ['tickets', 'load'] as const,
  detail: (ticketId: string) => ['tickets', 'detail', ticketId] as const,
  conversation: (ticketId: string) => ['tickets', 'conversation', ticketId] as const,
}

/** Staff and field users, shared by the board filters and the assignee picker. */
export const staffKeys = {
  list: () => ['staff', 'list'] as const,
}
