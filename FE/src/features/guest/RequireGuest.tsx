import { useQuery } from '@tanstack/react-query'
import { Navigate, Outlet } from 'react-router'
import { guestDemoAccountsOptions, guestMeOptions } from '@/client/@tanstack/react-query.gen'
import { StatusCard } from '@/components/status-card'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { isUnauthorized } from '@/lib/api'
import { browserLang, guestLang, t } from '@/lib/i18n'
import { GuestHeader } from './GuestHeader'
import { InvalidLinkCard } from './InvalidLinkCard'

function GuardSkeleton() {
  return (
    <div className="mx-auto max-w-160 p-6" aria-busy="true">
      <Skeleton className="h-12 w-full" />
      <Skeleton className="mt-6 h-64 w-full rounded-card" />
    </div>
  )
}

export function RequireGuest() {
  const { data: me, error, isPending, refetch } = useQuery({ ...guestMeOptions(), retry: false })
  const signedOut = isUnauthorized(error)
  // Only a signed-out guest needs the demo list: it decides between sign-in and an invalid link.
  const demo = useQuery({ ...guestDemoAccountsOptions(), enabled: signedOut, retry: false })

  if (isPending) return <GuardSkeleton />

  if (signedOut) {
    if (demo.isPending) return <GuardSkeleton />
    if (demo.isSuccess) return <Navigate to="/guest/login" replace />
    return <InvalidLinkCard />
  }

  if (!me) {
    const lang = browserLang()
    return (
      <StatusCard title={t(lang, 'error.generic')} role="alert">
        <Button variant="secondary" onClick={() => refetch()}>
          {t(lang, 'tryAgain')}
        </Button>
      </StatusCard>
    )
  }

  const lang = guestLang(me.language)
  return (
    <div className="mx-auto flex h-dvh max-w-160 flex-col">
      <GuestHeader lang={lang} />
      <Outlet />
    </div>
  )
}
