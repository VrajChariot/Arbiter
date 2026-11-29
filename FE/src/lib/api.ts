import { client } from '@/client/client.gen'

export type SessionKind = 'staff' | 'guest'

const TAB_SESSION_HEADER = 'x-tab-session'
const STAFF_TOKEN_HEADER = 'x-staff-token'
const GUEST_TOKEN_HEADER = 'x-guest-token'
const WS_PROTOCOL = 'arbiter.v1'
const WS_TOKEN_PREFIX = 'arbiter.token.'

const TOKEN_KEY: Record<SessionKind, string> = {
  staff: 'arbiter.staff.token',
  guest: 'arbiter.guest.token',
}
const OWNER_TAB_KEY: Record<SessionKind, string> = {
  staff: 'arbiter.staff.ownerTab',
  guest: 'arbiter.guest.ownerTab',
}

/**
 * Unique per-tab id kept in `window.name` (survives reloads, never copied by "Duplicate Tab").
 * Used so logging out or switching accounts in a duplicated tab does not revoke the original tab's session.
 */
function currentTabId(): string {
  if (!window.name.startsWith('arbiter-tab:')) {
    window.name = `arbiter-tab:${crypto.randomUUID()}`
  }
  return window.name
}

export function getTabToken(kind: SessionKind): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY[kind])
  } catch {
    return null
  }
}

export function setTabToken(kind: SessionKind, token: string | null): void {
  try {
    if (token) {
      window.sessionStorage.setItem(TOKEN_KEY[kind], token)
      window.sessionStorage.setItem(OWNER_TAB_KEY[kind], currentTabId())
    } else {
      window.sessionStorage.removeItem(TOKEN_KEY[kind])
      window.sessionStorage.removeItem(OWNER_TAB_KEY[kind])
    }
  } catch {
    // Storage blocked: requests stay unauthenticated outside memory.
  }
}

export function isTabTokenOwner(kind: SessionKind): boolean {
  try {
    const owner = window.sessionStorage.getItem(OWNER_TAB_KEY[kind])
    return !owner || owner === currentTabId()
  } catch {
    return true
  }
}

/** Drops a cloned token in a duplicated tab before signing in as someone else, leaving the source tab intact. */
export function releaseSharedTabToken(kind: SessionKind): void {
  if (!isTabTokenOwner(kind)) setTabToken(kind, null)
}

export function tabAuthHeaders(): Record<string, string> {
  const headers: Record<string, string> = { [TAB_SESSION_HEADER]: '1' }
  const staff = getTabToken('staff')
  const guest = getTabToken('guest')
  if (staff) headers[STAFF_TOKEN_HEADER] = staff
  if (guest) headers[GUEST_TOKEN_HEADER] = guest
  return headers
}

export function wsProtocols(kind: SessionKind): string[] {
  const token = getTabToken(kind)
  return token ? [WS_PROTOCOL, `${WS_TOKEN_PREFIX}${token}`] : [WS_PROTOCOL]
}

client.interceptors.request.use((request) => {
  for (const [key, value] of Object.entries(tabAuthHeaders())) {
    request.headers.set(key, value)
  }
  return request
})

client.interceptors.response.use((response, request) => {
  const staffToken = response.headers.get(STAFF_TOKEN_HEADER)
  if (staffToken !== null) setTabToken('staff', staffToken || null)
  const guestToken = response.headers.get(GUEST_TOKEN_HEADER)
  if (guestToken !== null) setTabToken('guest', guestToken || null)

  const pathname = new URL(request.url, window.location.origin).pathname
  if (response.status === 401 && pathname === '/api/auth/me') setTabToken('staff', null)
  if (response.status === 401 && pathname === '/api/auth/guest/me') setTabToken('guest', null)
  return response
})

/** Error thrown for every non-2xx API response: keeps the status and the server's `detail`. */
export class ApiError extends Error {
  status: number

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
  }
}

function detailOf(body: unknown): string {
  if (body && typeof body === 'object' && 'detail' in body) {
    const d = (body as { detail: unknown }).detail
    if (typeof d === 'string') return d
  }
  return typeof body === 'string' ? body : ''
}

client.interceptors.error.use((error, response) =>
  response ? new ApiError(response.status, detailOf(error)) : error,
)

export function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401
}

/** Server text is shown only for client errors other than 401; 401 and 5xx always get the caller's generic message. */
export function errorMessage(error: unknown, fallback: string): string {
  const showable = error instanceof ApiError && error.status !== 401 && error.status < 500
  return showable && error.message ? error.message : fallback
}
