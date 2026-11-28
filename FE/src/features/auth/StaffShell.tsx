import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'
import { NavLink, useNavigate } from 'react-router'
import { toast } from 'sonner'
import { logout } from '@/client/sdk.gen'
import { healthOptions } from '@/client/@tanstack/react-query.gen'
import type { StaffMe } from '@/client/types.gen'
import { Logo } from '@/components/logo'
import { Button } from '@/components/ui/button'
import { ticketKeys } from '@/features/board/queries'
import { t } from '@/lib/i18n'
import { useLiveEvents } from '@/lib/live'
import { useTheme } from '@/lib/theme'
import { cn } from '@/lib/utils'

const RECONNECT_GRACE_MS = 3000

function HealthDot() {
  const { isSuccess } = useQuery({ ...healthOptions(), refetchInterval: 15_000, retry: false })
  const label = t('en', isSuccess ? 'backend.up' : 'backend.down')
  return (
    <span title={label} className="inline-flex items-center gap-2">
      <span
        aria-hidden
        className={cn('size-2 rounded-full', isSuccess ? 'bg-foreground' : 'bg-destructive')}
      />
      <span className="sr-only">{label}</span>
    </span>
  )
}

function ReconnectBanner({ connected }: { connected: boolean }) {
  const [show, setShow] = useState(false)
  useEffect(() => {
    if (connected) return
    const id = setTimeout(() => setShow(true), RECONNECT_GRACE_MS)
    return () => {
      clearTimeout(id)
      setShow(false)
    }
  }, [connected])
  if (!show || connected) return null
  return (
    <div role="status" className="t-sans-12 bg-warning px-4 py-2 text-center text-warning-foreground">
      {t('en', 'reconnecting')}
    </div>
  )
}

export function StaffShell({ me, children }: { me: StaffMe; children: ReactNode }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { toggle } = useTheme()
  const refreshTickets = () => void queryClient.invalidateQueries({ queryKey: ticketKeys.all })
  const { connected } = useLiveEvents(
    'staff',
    (event) => {
      if (event.type === 'ticket') refreshTickets()
    },
    undefined,
    refreshTickets,
  )
  const [leaving, setLeaving] = useState(false)

  const signOut = async () => {
    setLeaving(true)
    try {
      await logout({ throwOnError: true })
      queryClient.clear()
      navigate('/login', { replace: true })
    } catch {
      setLeaving(false)
      toast(t('en', 'error.generic'))
    }
  }

  const tabs = [
    { to: '/console', label: t('en', 'nav.console'), show: true },
    { to: '/board', label: t('en', 'nav.board'), show: true },
    { to: '/manager', label: t('en', 'nav.manager'), show: me.role === 'manager' },
  ].filter((tab) => tab.show)

  return (
    <div className="flex min-h-dvh flex-col">
      <div className="t-sans-12 bg-secondary px-4 py-2.5 text-center text-secondary-foreground lg:text-[14px]">
        {t('en', 'demoBanner')}
      </div>
      <header className="container-page flex flex-wrap items-center gap-x-6 gap-y-3 py-3 sm:h-16 sm:py-0 lg:h-20">
        <div className="flex items-center gap-3">
          <Logo />
          <span className="t-display-24 hidden sm:inline">Arbiter</span>
        </div>
        <nav aria-label="Main" className="order-last w-full rounded-lg bg-muted p-1 sm:order-none sm:w-auto">
          <ul className="flex gap-1">
            {tabs.map((tab) => (
              <li key={tab.to}>
                <NavLink
                  to={tab.to}
                  className={({ isActive }) =>
                    cn(
                      't-display-14m inline-flex h-8 items-center rounded-md px-3',
                      isActive ? 'bg-background shadow-sm' : 'text-foreground/70',
                    )
                  }
                >
                  {tab.label}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>
        <div className="ml-auto flex items-center gap-4">
          <HealthDot />
          <span className="t-sans-14 hidden sm:block">
            {me.name}
            <span className="t-sans-12uc ml-2 text-foreground/70">{me.role}</span>
          </span>
          <Button variant="secondary" onClick={toggle} aria-label={t('en', 'theme.toggle')}>
            ◐
          </Button>
          <Button variant="secondary" onClick={signOut} loading={leaving}>
            {t('en', 'logout')}
          </Button>
        </div>
      </header>
      <ReconnectBanner connected={connected} />
      <main className="container-page flex-1 py-6">{children}</main>
    </div>
  )
}
