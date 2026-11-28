import type { Role } from '@/client/types.gen'

export function roleHome(role: Role): string {
  return role === 'manager' ? '/board' : '/console'
}

export function homeLabel(role: Role): string {
  return role === 'manager' ? 'Board' : 'Console'
}

/** `?next=` is honoured only for same-origin paths. */
export function safeNext(next: string | null): string | null {
  return next && next.startsWith('/') && !next.startsWith('//') && !next.startsWith('/\\')
    ? next
    : null
}
