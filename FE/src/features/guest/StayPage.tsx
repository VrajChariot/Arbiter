import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { guestBookingOptions } from '@/client/@tanstack/react-query.gen'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { isUnauthorized } from '@/lib/api'
import { browserLang, formatDate, guestLang, t, type Lang } from '@/lib/i18n'
import { useSessionEnds } from './guestSession'

export function StayPage() {
  const booking = useQuery({ ...guestBookingOptions(), retry: false })
  useSessionEnds(booking.error)
  const lang: Lang = booking.data ? guestLang(booking.data.language) : browserLang()

  if (isUnauthorized(booking.error) || booking.isPending) {
    return (
      <div className="flex flex-col gap-4 p-4 sm:p-6" aria-busy="true">
        <Skeleton className="h-8 w-40" />
        <Skeleton className="h-36 w-full rounded-card" />
      </div>
    )
  }

  if (booking.isError || !booking.data) {
    return (
      <div className="flex flex-col items-start gap-3 p-4 sm:p-6">
        <h1 className="t-display-24">{t(lang, 'guestportal.nav.stay')}</h1>
        <p role="alert" className="t-sans-14">
          {t(lang, 'guestportal.stay.error')}
        </p>
        <Button variant="secondary" onClick={() => void booking.refetch()}>
          {t(lang, 'tryAgain')}
        </Button>
      </div>
    )
  }

  const stay = booking.data
  return (
    <div className="flex flex-col gap-6 p-4 sm:p-6">
      <h1 className="t-display-24">{t(lang, 'guestportal.nav.stay')}</h1>
      <Link
        to="/guest/booking"
        className="flex flex-col gap-3 rounded-card border border-border bg-card p-4 outline-none transition-colors hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="t-display-20">{stay.unit_name}</span>
        <span className="t-sans-14 text-foreground/70">
          {formatDate(stay.check_in, lang)} – {formatDate(stay.check_out, lang)}
        </span>
        <span className="t-mono-12uc text-foreground/70">
          {t(lang, 'guestportal.booking.nights', { n: String(stay.nights) })}
        </span>
      </Link>
    </div>
  )
}
