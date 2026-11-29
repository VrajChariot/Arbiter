import { useCallback, useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { guestMeQueryKey } from '@/client/@tanstack/react-query.gen'
import { isUnauthorized } from '@/lib/api'

/**
 * A 401 on any guest request means the session is gone. Refetching `guestMe` lets the
 * route guard (`RequireGuest`) decide where to send the guest: login or the invalid-link card.
 * Returns the same callback for live-socket 401s.
 */
export function useSessionEnds(error: unknown): () => void {
  const queryClient = useQueryClient()
  const endSession = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: guestMeQueryKey() })
  }, [queryClient])
  useEffect(() => {
    if (isUnauthorized(error)) endSession()
  }, [error, endSession])
  return endSession
}
