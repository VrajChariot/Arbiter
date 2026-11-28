import { useQuery } from '@tanstack/react-query'
import { guestMeOptions } from '@/client/@tanstack/react-query.gen'
import { guestLang, t } from '@/lib/i18n'
import { InvalidLinkCard } from './InvalidLinkCard'
import { useLiveEvents } from '@/lib/live'
import { useState } from 'react'

export function GuestPage() {
  const { data: me } = useQuery(guestMeOptions())
  const [revoked, setRevoked] = useState(false)
  useLiveEvents('guest', undefined, () => setRevoked(true))
  if (revoked) return <InvalidLinkCard />
  if (!me) return null
  const lang = guestLang(me.language)
  const firstName = me.guest_name.split(' ')[0]
  return (
    <main className="flex-1 p-6">
      <div className="t-sans-14 max-w-[75%] rounded-card rounded-br-md bg-background-inverse p-4 text-text-inverse">
        {t(lang, 'guest.greeting', { name: firstName, unit: me.unit_name })}
      </div>
    </main>
  )
}
