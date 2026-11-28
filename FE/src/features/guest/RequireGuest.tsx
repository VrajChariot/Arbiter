import { useQuery } from '@tanstack/react-query'
import { Outlet } from 'react-router'
import { guestMeOptions } from '@/client/@tanstack/react-query.gen'
import { Skeleton } from '@/components/ui/skeleton'
import { StatusCard } from '@/components/status-card'
import { Button } from '@/components/ui/button'
import { isUnauthorized } from '@/lib/api'
import { browserLang, t } from '@/lib/i18n'
import { GuestHeader } from './GuestHeader'
import { InvalidLinkCard } from './InvalidLinkCard'

export function RequireGuest() {
  const { data: me, error, isPending, refetch } = useQuery({ ...guestMeOptions(), retry: false })
  if (isPending) {
    return (
      <div className="mx-auto max-w-160 p-6">
        <Skeleton className="h-12 w-full" />
        <Skeleton className="mt-6 h-64 w-full rounded-card" />
      </div>
    )
  }
  if (isUnauthorized(error)) return <InvalidLinkCard />
  if (error || !me) {
    const lang = browserLang()
    return (
      <StatusCard title={t(lang, 'error.generic')} role="alert">
        <Button variant="secondary" onClick={() => refetch()}>
          {t(lang, 'tryAgain')}
        </Button>
      </StatusCard>
    )
  }
  return (
    <div className="mx-auto flex min-h-dvh max-w-160 flex-col">
      <GuestHeader me={me} />
      <Outlet />
    </div>
  )
}
