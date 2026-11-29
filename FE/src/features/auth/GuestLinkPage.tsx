import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { useNavigate, useParams } from 'react-router'
import { guestExchangeMutation, guestMeQueryKey } from '@/client/@tanstack/react-query.gen'
import { Logo } from '@/components/logo'
import { Skeleton } from '@/components/ui/skeleton'
import { InvalidLinkCard } from '@/features/guest/InvalidLinkCard'
import { releaseSharedTabToken } from '@/lib/api'
import { browserLang, t } from '@/lib/i18n'

export function GuestLinkPage() {
  const { token } = useParams()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const started = useRef(false)
  const exchange = useMutation({
    ...guestExchangeMutation(),
    onSuccess: (me) => {
      queryClient.setQueryData(guestMeQueryKey(), me)
      // The token leaves the URL and the history.
      navigate('/guest', { replace: true })
    },
  })

  useEffect(() => {
    // StrictMode runs effects twice in dev; the exchange must happen once.
    if (started.current || !token) return
    started.current = true
    releaseSharedTabToken('guest')
    exchange.mutate({ body: { token } })
  }, [token, exchange])

  if (exchange.isError || !token) return <InvalidLinkCard />
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-6 p-6">
      <Logo />
      <div role="status" className="flex flex-col items-center gap-3">
        <Skeleton className="h-4 w-48" />
        <p className="t-sans-14 text-foreground/70">{t(browserLang(), 'guest.opening')}</p>
      </div>
    </main>
  )
}
