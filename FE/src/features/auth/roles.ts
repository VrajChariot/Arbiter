/** Both roles land on the ticket board; a specialist sees only their own tickets there. */
export function roleHome(): string {
  return '/tickets'
}

/** `?next=` is honoured only for same-origin paths. */
export function safeNext(next: string | null): string | null {
  return next && next.startsWith('/') && !next.startsWith('//') && !next.startsWith('/\\')
    ? next
    : null
}
