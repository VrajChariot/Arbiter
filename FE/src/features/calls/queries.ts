/** `callKeys.ringing` is refetched on every `call` push and on socket reconnect. */
export const callKeys = {
  ringing: ['calls', 'ringing'] as const,
}
