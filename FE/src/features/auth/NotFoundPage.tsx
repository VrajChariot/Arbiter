import { Link } from 'react-router'
import { StatusCard } from '@/components/status-card'
import { browserLang, t } from '@/lib/i18n'

export function NotFoundPage() {
  const lang = browserLang()
  return (
    <StatusCard title={t(lang, 'notFound')}>
      <Link to="/" className="btn btn-secondary">
        {t(lang, 'goHome')}
      </Link>
    </StatusCard>
  )
}
