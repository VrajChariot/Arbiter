import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { guestBookingOptions } from '@/client/@tanstack/react-query.gen'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { isUnauthorized } from '@/lib/api'
import { browserLang, formatDate, guestLang, t, type Lang } from '@/lib/i18n'
import { useSessionEnds } from './guestSession'

export function BookingPage() {
  const booking = useQuery({ ...guestBookingOptions(), retry: false })
  useSessionEnds(booking.error)
  const lang: Lang = booking.data ? guestLang(booking.data.language) : browserLang()

  if (isUnauthorized(booking.error) || booking.isPending) {
    return (
      <div className="flex flex-col gap-4 p-4 sm:p-6" aria-busy="true">
        <Skeleton className="h-8 w-56" />
        <Skeleton className="h-48 w-full rounded-card" />
      </div>
    )
  }

  if (booking.isError || !booking.data) {
    return (
      <div className="flex flex-col items-start gap-3 p-4 sm:p-6">
        <Link to="/guest" className="t-sans-14 text-foreground/70 hover:text-foreground">
          ‹ {t(lang, 'guestportal.nav.stay')}
        </Link>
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
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="flex flex-col gap-6 p-4 sm:p-6">
        <Link to="/guest" className="t-sans-14 w-fit text-foreground/70 hover:text-foreground">
          ‹ {t(lang, 'guestportal.nav.stay')}
        </Link>
        <header className="flex flex-col gap-1">
          <h1 className="t-display-24">{stay.unit_name}</h1>
          <p className="t-sans-14 text-foreground/70">
            {stay.address}, {stay.city}
          </p>
        </header>
        <dl className="grid grid-cols-2 gap-4 rounded-card border border-border bg-card p-4">
          <div className="flex flex-col gap-1">
            <dt className="t-sans-14 text-foreground/70">{t(lang, 'guestportal.booking.checkIn')}</dt>
            <dd className="t-sans-14">{formatDate(stay.check_in, lang)}</dd>
          </div>
          <div className="flex flex-col gap-1">
            <dt className="t-sans-14 text-foreground/70">{t(lang, 'guestportal.booking.checkOut')}</dt>
            <dd className="t-sans-14">{formatDate(stay.check_out, lang)}</dd>
          </div>
          <div className="col-span-2">
            <dd className="t-sans-14">
              {t(lang, 'guestportal.booking.nights', { n: String(stay.nights) })}
              {stay.guests > 0 && <> · {t(lang, 'guestportal.booking.guests', { n: String(stay.guests) })}</>}
            </dd>
          </div>
        </dl>
      </div>
      <div className="sticky bottom-0 mt-auto border-t border-border bg-background p-4 sm:static sm:border-0 sm:bg-transparent sm:px-6 sm:pb-6">
        <Link to="/guest/support" className="btn btn-primary w-full sm:w-auto">
          {t(lang, 'guestportal.nav.support')}
        </Link>
      </div>
    </div>
  )
}
