import { useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Chip } from '@/components/ui/chip'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Skeleton } from '@/components/ui/skeleton'
import {
  approveOutbound,
  closeUnit,
  issueGuestLink,
  listOutbound,
  listUnitHolds,
  listUnitReservations,
  listUnits,
  metricsSummary,
  rejectOutbound,
} from '@/client/sdk.gen'
import { errorMessage } from '@/lib/api'
import { t, type Lang } from '@/lib/i18n'

const LANG: Lang = 'en'

type Tab = 'units' | 'approvals' | 'performance'

export function ManagerPage() {
  const [tab, setTab] = useState<Tab>('units')
  const tabs: { key: Tab; label: string }[] = [
    { key: 'units', label: t(LANG, 'manager.tab.units') },
    { key: 'approvals', label: t(LANG, 'manager.tab.approvals') },
    { key: 'performance', label: t(LANG, 'manager.tab.performance') },
  ]
  return (
    <div className="flex flex-col gap-4 p-4">
      <h1 className="t-display-20">{t(LANG, 'nav.manager')}</h1>
      <div role="tablist" className="flex gap-2">
        {tabs.map((item) => (
          <Button
            key={item.key}
            role="tab"
            aria-selected={tab === item.key}
            variant={tab === item.key ? 'primary' : 'secondary'}
            onClick={() => setTab(item.key)}
          >
            {item.label}
          </Button>
        ))}
      </div>
      {tab === 'units' && <UnitsTab />}
      {tab === 'approvals' && <ApprovalsTab />}
      {tab === 'performance' && <PerformanceTab />}
    </div>
  )
}

function UnitsTab() {
  const units = useQuery({
    queryKey: ['manager', 'units'],
    queryFn: async () => (await listUnits({ throwOnError: true })).data,
  })
  const holds = useQuery({
    queryKey: ['manager', 'holds'],
    queryFn: async () => (await listUnitHolds({ query: { status: 'active' }, throwOnError: true })).data,
  })
  const release = useQuery({
    queryKey: ['manager', 'holds-release'],
    queryFn: async () =>
      (await listUnitHolds({ query: { status: 'release_proposed' }, throwOnError: true })).data,
  })
  const [closing, setClosing] = useState<string | null>(null)

  if (units.isPending) return <Skeleton className="h-24 w-full" />
  if (units.isError) return <p className="text-sm">{errorMessage(units.error, t(LANG, 'manager.error'))}</p>
  const rows = units.data ?? []
  if (rows.length === 0) return <p>{t(LANG, 'manager.empty')}</p>

  return (
    <div className="flex flex-col gap-3">
      {rows.map((unit) => {
        const hold = holds.data?.find((h) => h.unit_id === unit.id)
        const needsRelease = release.data?.some((h) => h.unit_id === unit.id)
        return (
          <Card key={unit.id} className="flex flex-col gap-3 p-4">
            <div className="flex flex-wrap items-center gap-2">
              <span className="t-display-20">{unit.name}</span>
              {hold && (
                <Chip tone="warn">
                  {t(LANG, 'manager.held')} · {ageLabel(hold.placed_at)}
                </Chip>
              )}
              {needsRelease && <Chip tone="danger">{t(LANG, 'manager.needsRelease')}</Chip>}
              <Button className="ml-auto" variant="secondary" onClick={() => setClosing(unit.id)}>
                {t(LANG, 'manager.closeUnit')}
              </Button>
            </div>
            <Reservations unitId={unit.id} />
            {closing === unit.id && <CloseUnitDialog unitId={unit.id} onDone={() => setClosing(null)} />}
          </Card>
        )
      })}
    </div>
  )
}

function ageLabel(placedAt: string): string {
  const hours = Math.max(0, Math.round((Date.now() - new Date(placedAt).getTime()) / 3_600_000))
  return hours < 24 ? `${hours} h` : `${Math.round(hours / 24)} d`
}

function Reservations({ unitId }: { unitId: string }) {
  const reservations = useQuery({
    queryKey: ['manager', 'reservations', unitId],
    queryFn: async () =>
      (await listUnitReservations({ path: { unit_id: unitId }, throwOnError: true })).data,
  })
  const [links, setLinks] = useState<Record<string, string>>({})
  const copy = useMutation({
    mutationFn: async (reservationId: string) =>
      (
        await issueGuestLink({
          path: { reservation_id: reservationId },
          throwOnError: true,
        })
      ).data,
    onSuccess: (data, reservationId) => {
      const url = (data as { url?: string } | undefined)?.url
      if (url) {
        setLinks((prev) => ({ ...prev, [reservationId]: url }))
        void navigator.clipboard?.writeText(url)
      }
    },
  })

  if (reservations.isPending) return <Skeleton className="h-10 w-full" />
  return (
    <ul className="flex flex-col gap-2 text-sm">
      {(reservations.data ?? []).map((r) => (
        <li key={r.reservation_id} className="flex flex-wrap items-center gap-2">
          <span>{r.guest_name}</span>
          <span className="text-muted-foreground">
            {r.check_in} – {r.check_out}
          </span>
          <Button variant="secondary" onClick={() => copy.mutate(r.reservation_id)}>
            {t(LANG, 'manager.copyGuestLink')}
          </Button>
          {links[r.reservation_id] && (
            <code className="break-all text-xs">{links[r.reservation_id]}</code>
          )}
        </li>
      ))}
    </ul>
  )
}

function CloseUnitDialog({ unitId, onDone }: { unitId: string; onDone: () => void }) {
  const queryClient = useQueryClient()
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)
  const submit = useMutation({
    mutationFn: async () =>
      (
        await closeUnit({
          path: { unit_id: unitId },
          body: { start, end, reason },
          throwOnError: true,
        })
      ).data,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['manager'] })
      onDone()
    },
    onError: (err) => setError(errorMessage(err, t(LANG, 'manager.error'))),
  })

  return (
    <form
      className="flex flex-col gap-3 rounded-md border p-3"
      onSubmit={(e) => {
        e.preventDefault()
        setError(null)
        submit.mutate()
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label={t(LANG, 'manager.start')}>
          <Input type="date" value={start} onChange={(e) => setStart(e.target.value)} required />
        </Field>
        <Field label={t(LANG, 'manager.end')}>
          <Input type="date" value={end} onChange={(e) => setEnd(e.target.value)} required />
        </Field>
      </div>
      <Field label={t(LANG, 'manager.reason')}>
        <Input value={reason} onChange={(e) => setReason(e.target.value)} required maxLength={500} />
      </Field>
      {error && <p className="text-sm">{error}</p>}
      <div className="flex gap-2">
        <Button type="submit" disabled={submit.isPending}>
          {t(LANG, 'manager.submitClosure')}
        </Button>
        <Button type="button" variant="secondary" onClick={onDone}>
          {t(LANG, 'manager.cancel')}
        </Button>
      </div>
    </form>
  )
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1">
      <Label>{label}</Label>
      {children}
    </div>
  )
}

function ApprovalsTab() {
  const queryClient = useQueryClient()
  const drafts = useQuery({
    queryKey: ['manager', 'outbound', 'draft'],
    queryFn: async () => (await listOutbound({ query: { status: 'draft' }, throwOnError: true })).data,
  })
  const [edits, setEdits] = useState<Record<string, string>>({})
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['manager'] })
  const approve = useMutation({
    mutationFn: async (id: string) =>
      (
        await approveOutbound({
          path: { outbound_id: id },
          body: { text: edits[id] ?? null },
          throwOnError: true,
        })
      ).data,
    onSuccess: refresh,
  })
  const reject = useMutation({
    mutationFn: async (id: string) =>
      (await rejectOutbound({ path: { outbound_id: id }, throwOnError: true })).data,
    onSuccess: refresh,
  })

  if (drafts.isPending) return <Skeleton className="h-24 w-full" />
  const rows = drafts.data ?? []
  if (rows.length === 0) return <p>{t(LANG, 'manager.noDrafts')}</p>
  return (
    <div className="flex flex-col gap-3">
      {rows.map((row) => (
        <Card key={row.id} className="flex flex-col gap-2 p-4">
          <div className="text-sm text-muted-foreground">
            {row.guest_name} · {row.unit_name} · #{row.ticket_number}
          </div>
          <textarea
            className="min-h-24 w-full rounded-md border p-2 text-sm"
            value={edits[row.id] ?? row.text}
            onChange={(e) => setEdits((prev) => ({ ...prev, [row.id]: e.target.value }))}
          />
          <div className="flex gap-2">
            <Button onClick={() => approve.mutate(row.id)} disabled={approve.isPending}>
              {t(LANG, 'manager.approve')}
            </Button>
            <Button variant="secondary" onClick={() => reject.mutate(row.id)} disabled={reject.isPending}>
              {t(LANG, 'manager.reject')}
            </Button>
          </div>
        </Card>
      ))}
    </div>
  )
}

function PerformanceTab() {
  const summary = useQuery({
    queryKey: ['manager', 'metrics'],
    queryFn: async () => (await metricsSummary({ throwOnError: true })).data,
  })
  if (summary.isPending) return <Skeleton className="h-24 w-full" />
  const m = summary.data
  if (!m) return null
  const cards: { label: string; value: string }[] = [
    { label: t(LANG, 'manager.metric.tickets'), value: String(m.tickets_total) },
    { label: t(LANG, 'manager.metric.resolved'), value: pct(m.resolved_by_agent_pct) },
    { label: t(LANG, 'manager.metric.handoffs'), value: String(m.handoffs) },
    { label: t(LANG, 'manager.metric.suggestions'), value: pct(m.suggestion_acceptance_pct) },
    { label: t(LANG, 'manager.metric.tokens'), value: m.avg_tokens_per_ticket.toFixed(0) },
    {
      label: t(LANG, 'manager.metric.cost'),
      value: m.avg_cost_per_ticket_usd == null ? '—' : `$${m.avg_cost_per_ticket_usd.toFixed(4)}`,
    },
    { label: t(LANG, 'manager.metric.latency'), value: ms(m.agent_turn_p50_latency_ms) },
  ]
  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-3 sm:grid-cols-3">
        {cards.map((card) => (
          <Card key={card.label} className="p-4">
            <div className="text-sm text-muted-foreground">{card.label}</div>
            <div className="t-display-20">{card.value}</div>
          </Card>
        ))}
      </div>
      <Card className="p-4">
        <div className="mb-2 text-sm font-medium">{t(LANG, 'manager.triage')}</div>
        <ul className="flex flex-col gap-1 text-sm">
          {m.triage.map((row) => (
            <li key={row.model} className="flex gap-2">
              <span>{row.model}</span>
              <span>{row.calls}</span>
              <span>{ms(row.avg_latency_ms)}</span>
              <Chip tone={row.fallback_count > 0 ? 'warn' : 'neutral'}>
                {t(LANG, 'manager.fallbacks')} {row.fallback_count}
              </Chip>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}

function pct(value: number | null | undefined): string {
  return value == null ? '—' : `${value.toFixed(0)}%`
}

function ms(value: number | null | undefined): string {
  return value == null ? '—' : `${Math.round(value)} ms`
}
