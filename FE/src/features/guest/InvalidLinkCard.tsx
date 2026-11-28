import { StatusCard } from '@/components/status-card'
import { browserLang, t } from '@/lib/i18n'

/** No retry button (a retry cannot help) and no mention of staff. */
export function InvalidLinkCard() {
  return <StatusCard title={t(browserLang(), 'guest.linkInvalid')} role="alert" />
}
