import { useEffect, useRef } from 'react'
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router'
import { toast } from 'sonner'
import type { Role } from '@/client/types.gen'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusCard } from '@/components/status-card'
import { isUnauthorized } from '@/lib/api'
import { t } from '@/lib/i18n'
import { homeLabel, roleHome } from './roles'
import { StaffShell } from './StaffShell'
import { useMe } from './useMe'

export function RequireStaff({ roles }: { roles: Role[] }) {
  const { data: me, error, isPending, refetch } = useMe()
  const location = useLocation()
  const navigate = useNavigate()
  const wasSignedIn = useRef(false)
  useEffect(() => {
    if (me) wasSignedIn.current = true
  }, [me])

  const unauthorized = isUnauthorized(error)
  useEffect(() => {
    if (unauthorized && wasSignedIn.current) toast(t('en', 'login.sessionExpired'))
  }, [unauthorized])

  if (isPending) {
    return (
      <div className="p-6">
        <Skeleton className="h-10 w-full" />
        <Skeleton className="mt-6 h-64 w-full rounded-card" />
      </div>
    )
  }
  if (unauthorized) {
    const next = encodeURIComponent(location.pathname + location.search)
    return <Navigate to={`/login?next=${next}`} replace />
  }
  if (error || !me) {
    return (
      <StatusCard title={t('en', 'error.generic')} role="alert">
        <Button variant="secondary" onClick={() => refetch()}>
          {t('en', 'tryAgain')}
        </Button>
      </StatusCard>
    )
  }
  return (
    <StaffShell me={me}>
      {roles.includes(me.role) ? (
        <Outlet />
      ) : (
        <StatusCard title={t('en', 'forbidden')} role="alert" embedded>
          <Button variant="secondary" onClick={() => navigate(roleHome(me.role))}>
            {t('en', 'goTo', { home: homeLabel(me.role) })}
          </Button>
        </StatusCard>
      )}
    </StaffShell>
  )
}
