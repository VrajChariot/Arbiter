import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { NavLink, useNavigate } from 'react-router'
import { toast } from 'sonner'
import { demoState, listNotifications, logout, readNotification } from '@/client/sdk.gen'
import { healthOptions } from '@/client/@tanstack/react-query.gen'
import type { NotificationView, StaffMe } from '@/client/types.gen'
import { Logo } from '@/components/logo'
import { Button } from '@/components/ui/button'
import { exactTime, relativeTime } from '@/features/board/format'
import { ticketKeys } from '@/features/board/queries'
import { RingCard } from '@/features/calls/RingCard'
import { callKeys } from '@/features/calls/queries'
import { applySummaryReady, invalidateTicketCalls } from '@/features/calls/staffCallQueries'
import { isTabTokenOwner, setTabToken } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'
import { useLiveEvents, type LiveEvent } from '@/lib/live'
import { publishRtc, type RtcEvent } from '@/lib/rtc'
import { useTheme } from '@/lib/theme'
import { cn } from '@/lib/utils'

const RECONNECT_GRACE_MS = 3000
const notificationKeys = ['staff', 'notifications'] as const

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

function EmergencyBanner({
  item,
  onOpen,
}: {
  item: NotificationView
  onOpen: (item: NotificationView) => void
}) {
  return (
    <div
      role="alert"
      className="t-sans-14 flex flex-wrap items-center justify-center gap-3 bg-danger px-4 py-2.5 text-center text-danger-foreground"
    >
      <span className="font-medium">{item.title}.</span>
      <button
        type="button"
        onClick={() => onOpen(item)}
        className="t-mono-12uc underline underline-offset-2"
      >
        {t('en', 'emergency.open')}
      </button>
    </div>
  )
}

function NotificationBell({
  items,
  onSelect,
}: {
  items: NotificationView[]
  onSelect: (item: NotificationView) => void
}) {
  const [open, setOpen] = useState(false)
  const wrapRef = useRef<HTMLDivElement>(null)
  const unread = items.filter((n) => !n.read_at).length

  useEffect(() => {
    if (!open) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false)
    }
    const onPointer = (event: MouseEvent) => {
      if (!wrapRef.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onPointer)
    return () => {
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('mousedown', onPointer)
    }
  }, [open])

  return (
    <div ref={wrapRef} className="relative">
      <Button
        variant="secondary"
        onClick={() => setOpen((v) => !v)}
        aria-label={t('en', 'notifications.label')}
        aria-expanded={open}
        className="relative px-3"
      >
        <Bell aria-hidden className="size-4" />
        {unread > 0 && (
          <span className="t-mono-12uc ml-1.5 inline-flex min-w-5 items-center justify-center rounded-md bg-primary px-1 py-0.5 text-primary-foreground">
            {unread}
          </span>
        )}
      </Button>
      {open && (
        <div
          role="dialog"
          aria-label={t('en', 'notifications.label')}
          className="absolute right-0 z-50 mt-2 max-h-96 w-80 overflow-y-auto rounded-xl border border-border bg-popover p-2 text-popover-foreground shadow-lg"
        >
          {items.length === 0 ? (
            <p className="t-sans-14 p-3 text-foreground/70">{t('en', 'notifications.empty')}</p>
          ) : (
            <ul className="flex flex-col gap-1">
              {items.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    onClick={() => {
                      setOpen(false)
                      onSelect(item)
                    }}
                    className={cn(
                      'flex w-full flex-col items-start gap-1 rounded-lg px-3 py-2.5 text-left transition-colors hover:bg-card',
                      !item.read_at && 'bg-card',
                    )}
                  >
                    <div className="flex w-full items-center justify-between gap-2">
                      <span className="t-sans-14 flex items-center gap-2 font-medium">
                        {!item.read_at && (
                          <span aria-hidden className="size-2 shrink-0 rounded-full bg-destructive" />
                        )}
                        {item.title}
                      </span>
                      <span
                        title={exactTime(item.created_at, 'en')}
                        className="t-mono-12uc shrink-0 text-foreground/70"
                      >
                        {relativeTime(item.created_at, 'en')}
                      </span>
                    </div>
                    <span className="t-sans-12 line-clamp-2 text-foreground/70">{item.body}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}

function SimulatedClock() {
  const lang: Lang = navigator.language.startsWith('de') ? 'de' : 'en'
  const clock = useQuery({
    queryKey: ['demo', 'state'],
    queryFn: async () => {
      const res = await demoState()
      return res.error ? null : res.data
    },
    refetchInterval: 5_000,
    retry: false,
  })
  const iso = clock.data?.simulated_now
  if (!iso) return null
  const when = new Intl.DateTimeFormat(lang === 'de' ? 'de-DE' : 'en-GB', {
    weekday: 'short',
    day: '2-digit',
    month: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    timeZone: 'Europe/Berlin',
  }).format(new Date(iso))
  return (
    <span className="t-sans-12uc hidden rounded-md bg-muted px-2 py-1 md:inline-block">
      {t(lang, 'demo.simulated', { when })}
    </span>
  )
}

export function StaffShell({ me, children }: { me: StaffMe; children: ReactNode }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { toggle } = useTheme()
  const notifications = useQuery({
    queryKey: notificationKeys,
    queryFn: async () => (await listNotifications({ throwOnError: true })).data,
    retry: false,
  })
  const refreshTickets = () => void queryClient.invalidateQueries({ queryKey: ticketKeys.all })
  const refreshNotifications = () => void queryClient.invalidateQueries({ queryKey: notificationKeys })
  const [callEvent, setCallEvent] = useState<LiveEvent | null>(null)
  const { connected } = useLiveEvents(
    'staff',
    (event) => {
      if (event.type === 'ticket') refreshTickets()
      if (event.type === 'notification') refreshNotifications()
      if (event.type === 'call') {
        setCallEvent(event)
        void queryClient.invalidateQueries({ queryKey: callKeys.ringing })
        invalidateTicketCalls(queryClient)
      }
      if (event.type === 'rtc') publishRtc(event as RtcEvent)
      if (event.type === 'call_summary') applySummaryReady(queryClient, event.call_id as string)
    },
    undefined,
    () => {
      refreshTickets()
      refreshNotifications()
      void queryClient.invalidateQueries({ queryKey: callKeys.ringing })
    },
  )
  const [leaving, setLeaving] = useState(false)

  const openNotification = async (item: NotificationView) => {
    if (!item.read_at) {
      try {
        await readNotification({ path: { notification_id: item.id }, throwOnError: true })
        refreshNotifications()
      } catch {
        // Navigation still proceeds even if marking read fails transiently.
      }
    }
    const target = item.link ?? (item.ticket_id ? `/tickets/${item.ticket_id}` : null)
    if (target) navigate(target)
  }

  const signOut = async () => {
    setLeaving(true)
    if (!isTabTokenOwner('staff')) {
      setTabToken('staff', null)
      queryClient.clear()
      navigate('/login', { replace: true })
      return
    }
    try {
      await logout({ throwOnError: true })
      setTabToken('staff', null)
      queryClient.clear()
      navigate('/login', { replace: true })
    } catch {
      setLeaving(false)
      toast(t('en', 'error.generic'))
    }
  }

  const tabs = [
    { to: '/tickets', label: t('en', 'nav.tickets'), show: true },
    { to: '/manager', label: t('en', 'nav.manager'), show: me.role === 'manager' },
  ].filter((tab) => tab.show)

  const items = notifications.data ?? []
  const unreadEmergency = items.find((n) => n.kind === 'emergency' && !n.read_at)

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
        <div className="ml-auto flex items-center gap-3 sm:gap-4">
          <SimulatedClock />
          <HealthDot />
          <span className="t-sans-14 hidden sm:block">
            {me.name}
            <span className="t-sans-12uc ml-2 text-foreground/70">{me.role}</span>
          </span>
          <NotificationBell items={items} onSelect={(item) => void openNotification(item)} />
          <Button variant="secondary" onClick={toggle} aria-label={t('en', 'theme.toggle')}>
            ◐
          </Button>
          <Button variant="secondary" onClick={signOut} loading={leaving}>
            {t('en', 'logout')}
          </Button>
        </div>
      </header>
      {unreadEmergency && (
        <EmergencyBanner item={unreadEmergency} onOpen={(item) => void openNotification(item)} />
      )}
      <ReconnectBanner connected={connected} />
      <main className="container-page flex-1 py-6">{children}</main>
      <RingCard me={me} lastEvent={callEvent} />
    </div>
  )
}
