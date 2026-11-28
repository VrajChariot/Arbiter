import type { GuestMe } from '@/client/types.gen'
import { formatDate, guestLang } from '@/lib/i18n'

export function GuestHeader({ me }: { me: GuestMe }) {
  const lang = guestLang(me.language)
  return (
    <header className="shrink-0 border-b border-border px-6 py-4">
      <p className="t-display-20">{me.unit_name}</p>
      <p className="t-sans-12uc mt-2 text-foreground/70">
        {formatDate(me.check_in, lang)} – {formatDate(me.check_out, lang)}
      </p>
    </header>
  )
}
