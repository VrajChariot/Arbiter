import { useQuery } from '@tanstack/react-query'
import { meOptions } from '@/client/@tanstack/react-query.gen'

export function useMe() {
  return useQuery({ ...meOptions(), retry: false, staleTime: 60_000 })
}
