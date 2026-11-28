/** `ticketKeys.all` is the prefix for every ticket query; the staff socket invalidates it on each `ticket` push. */
export const ticketKeys = {
  all: ['tickets'] as const,
  list: () => ['tickets', 'list'] as const,
  detail: (ticketId: string) => ['tickets', 'detail', ticketId] as const,
}
