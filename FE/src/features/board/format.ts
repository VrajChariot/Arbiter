import { formatDate, type Lang } from '@/lib/i18n'

const MINUTE = 60_000
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR

/** "3 minutes ago", "in 2 hours" within 24 h, then an absolute date. Never seconds. */
export function relativeTime(iso: string, lang: Lang): string {
  const rtf = new Intl.RelativeTimeFormat(lang === 'de' ? 'de' : 'en', { numeric: 'auto' })
  const diff = Date.parse(iso) - Date.now()
  if (Math.abs(diff) >= DAY) return formatDate(iso, lang)
  if (Math.abs(diff) < HOUR) return rtf.format(Math.round(diff / MINUTE), 'minute')
  return rtf.format(Math.round(diff / HOUR), 'hour')
}

/** Exact timestamp for drawers and tooltips. */
export function exactTime(iso: string, lang: Lang): string {
  return new Intl.DateTimeFormat(lang === 'de' ? 'de-DE' : 'en-GB', {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(new Date(iso))
}

/** Enum-ish identifiers ("guest_contact") as readable text ("Guest contact"). Staff-facing only. */
export function humanize(value: string): string {
  const spaced = value.replace(/_/g, ' ').trim()
  return spaced.charAt(0).toUpperCase() + spaced.slice(1)
}

/** "Sat 12:00" within a week of now, else "12 Dec, 12:00". For due times next to a task. */
export function dueTime(iso: string, lang: Lang): string {
  const date = new Date(iso)
  const near = Math.abs(date.getTime() - Date.now()) < 6 * DAY
  return new Intl.DateTimeFormat(
    lang === 'de' ? 'de-DE' : 'en-GB',
    near
      ? { weekday: 'short', hour: '2-digit', minute: '2-digit' }
      : { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' },
  ).format(date)
}
