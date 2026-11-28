import { client } from '@/client/client.gen'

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
