import { Navigate } from 'react-router'
import { Skeleton } from '@/components/ui/skeleton'
import { roleHome } from './roles'
import { useMe } from './useMe'

export function HomeRedirect() {
  const { data: me, isPending } = useMe()
  if (isPending) return <Skeleton className="m-6 h-10" />
  return <Navigate to={me ? roleHome(me.role) : '/login'} replace />
}
