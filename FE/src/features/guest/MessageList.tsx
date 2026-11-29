import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import { Link } from 'react-router'
import { Chip, type ChipTone } from '@/components/ui/chip'
import type { GuestCaseSummary } from '@/client/types.gen'
import { t, type Lang, type StringKey } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import type { ChatItem } from './messages'

/** Within this distance of the bottom the log follows new messages; further up it shows a pill instead. */
const STICK_PX = 80
const UPDATED_CHIP_MS = 5000
const URL_PATTERN = /https?:\/\/[^\s<>"']+/g

type GuestCaseStatus = GuestCaseSummary['status']

type Props = {
  items: ChatItem[]
  cases: GuestCaseSummary[]
  lang: Lang
  typing: boolean
  slow: boolean
  onRetry: (item: ChatItem) => void
  ticketId?: string
}

const guestStatusTone: Record<GuestCaseStatus, ChipTone> = {
  open: 'neutral',
  in_progress: 'info',
  waiting: 'info',
  resolved: 'ok',
}

const guestStatusKey: Record<GuestCaseStatus, StringKey> = {
  open: 'guest.status.open',
  in_progress: 'guest.status.in_progress',
  waiting: 'guest.status.waiting',
  resolved: 'guest.status.resolved',
}

function timeOf(iso: string, lang: Lang): string {
  return new Intl.DateTimeFormat(lang === 'de' ? 'de-DE' : 'en-GB', { hour: '2-digit', minute: '2-digit' }).format(
    new Date(iso),
  )
}

function linkLabel(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl)
    return parsed.hostname.replace(/^www\./, '')
  } catch {
    return rawUrl
  }
}

/** Renders external URLs as clickable links with site name + ↗ (`UX_GUIDELINES.md` §5.9). */
function renderLinkedText(text: string): ReactNode {
  const parts: ReactNode[] = []
  let cursor = 0
  for (const match of text.matchAll(URL_PATTERN)) {
    const index = match.index ?? 0
    if (index > cursor) parts.push(text.slice(cursor, index))
    let url = match[0]
    let trailing = ''
    while (/[.,;:!?)]$/.test(url)) {
      trailing = url.slice(-1) + trailing
      url = url.slice(0, -1)
    }
    parts.push(
      <a
        key={`${index}-${url}`}
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        className="underline underline-offset-2"
      >
        {linkLabel(url)} ↗
      </a>,
    )
    if (trailing) parts.push(trailing)
    cursor = index + match[0].length
  }
  if (cursor === 0) return text
  if (cursor < text.length) parts.push(text.slice(cursor))
  return parts
}

function CaseSummaryCard({ summary, lang, ticketId }: { summary: GuestCaseSummary; lang: Lang; ticketId?: string }) {
  const count = summary.update_count ?? 1
  const prevCount = useRef(count)
  const [justUpdated, setJustUpdated] = useState(false)
  const [flashGen, setFlashGen] = useState(0)

  useEffect(() => {
    if (count > prevCount.current) {
      prevCount.current = count
      setJustUpdated(true)
      setFlashGen((n) => n + 1)
      const timer = setTimeout(() => setJustUpdated(false), UPDATED_CHIP_MS)
      return () => clearTimeout(timer)
    }
    prevCount.current = count
  }, [count])

  if (ticketId !== undefined && summary.ticket_id !== ticketId) {
    return (
      <div className="mt-2 flex max-w-[75%] flex-col gap-1.5 rounded-xl border border-border bg-card px-3.5 py-3 text-card-foreground">
        <span className="t-mono-12uc text-foreground/70">ARB-{summary.number}</span>
        <p className="t-sans-14">{t(lang, 'guestportal.thread.split', { title: summary.what })}</p>
        <Link to={`/guest/support/${summary.ticket_id}`} className="btn btn-secondary mt-1 self-start">
          {t(lang, 'guestportal.thread.open')}
        </Link>
      </div>
    )
  }

  return (
    <div
      key={flashGen > 0 ? `${summary.id}-${flashGen}` : summary.id}
      aria-live="polite"
      className={cn(
        'mt-2 flex max-w-[75%] flex-col gap-1.5 rounded-xl border border-border bg-card px-3.5 py-3 text-card-foreground',
        flashGen > 0 && 'update-highlight',
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="t-mono-12uc text-foreground/70">ARB-{summary.number}</span>
        <div className="flex flex-wrap items-center gap-1.5">
          {justUpdated && <Chip tone="ok">{t(lang, 'guest.case.updated')}</Chip>}
          <Chip tone={guestStatusTone[summary.status]}>{t(lang, guestStatusKey[summary.status])}</Chip>
        </div>
      </div>
      <p className="t-sans-14 font-medium">{summary.what}</p>
      <p className="t-sans-12 text-foreground/70">{t(lang, 'guest.case.next', { step: summary.next_step })}</p>
    </div>
  )
}

function Bubble({
  item,
  attachedCases,
  lang,
  showSender,
  showTime,
  onRetry,
  ticketId,
}: {
  item: ChatItem
  attachedCases: GuestCaseSummary[]
  lang: Lang
  showSender: boolean
  showTime: boolean
  onRetry: () => void
  ticketId?: string
}) {
  const isGuest = item.role === 'guest'
  const sender = item.role === 'agent' ? t(lang, 'guest.sender.agent') : t(lang, 'guest.sender.human')
  const tone = isGuest
    ? 'max-w-[75%] rounded-br-md bg-background-secondary text-text-default'
    : item.role === 'agent'
      ? 'max-w-[75%] rounded-bl-md bg-background-inverse text-text-inverse'
      : 'max-w-[75%] rounded-bl-md bg-background-highlight text-text-static-dark'

  return (
    <div className={cn('flex flex-col', isGuest ? 'items-end' : 'items-start')}>
      {showSender && !isGuest && <span className="t-sans-12 mb-1 px-1 text-muted-foreground">{sender}</span>}
      <div
        className={cn(
          'rounded-card px-4 py-3 break-words whitespace-pre-wrap [overflow-wrap:anywhere] t-sans-14',
          tone,
          item.local === 'sending' && 'opacity-60',
        )}
      >
        {renderLinkedText(item.text)}
        {item.kind === 'emergency' && (
          <a
            href="tel:112"
            className="mt-3 flex min-h-11 items-center justify-center rounded-md bg-destructive px-4 t-sans-14 font-medium text-destructive-foreground"
          >
            {t(lang, 'chat.call112')}
          </a>
        )}
      </div>
      {attachedCases.map((c) => (
        <CaseSummaryCard key={c.id} summary={c} lang={lang} ticketId={ticketId} />
      ))}
      {item.local === 'sending' && (
        <span className="t-sans-12 mt-1 px-1 text-muted-foreground">{t(lang, 'chat.sending')}</span>
      )}
      {item.local === 'failed' && (
        <button
          type="button"
          onClick={onRetry}
          className="t-sans-12 mt-1 min-h-11 px-1 text-left text-destructive underline underline-offset-2"
        >
          {t(lang, 'chat.failed')}
        </button>
      )}
      {showTime && !item.local && (
        <span className="t-sans-12 mt-1 px-1 text-muted-foreground">{timeOf(item.at, lang)}</span>
      )}
    </div>
  )
}

function TypingIndicator({ lang, slow }: { lang: Lang; slow: boolean }) {
  return (
    <div className="mt-4 flex flex-col items-start" role="status">
      <span className="inline-flex gap-1.5 rounded-card rounded-bl-md bg-background-inverse px-4 py-3 text-text-inverse">
        {[0, 150, 300].map((delay) => (
          <span
            key={delay}
            aria-hidden
            className="size-1.5 animate-pulse rounded-full bg-current"
            style={{ animationDelay: `${delay}ms` }}
          />
        ))}
      </span>
      <span className="t-sans-12 mt-1 px-1 text-muted-foreground">{t(lang, 'chat.typing')}</span>
      {slow && <span className="t-sans-12 mt-1 px-1 text-muted-foreground">{t(lang, 'chat.slow')}</span>}
    </div>
  )
}

export function MessageList({ items, cases, lang, typing, slow, onRetry, ticketId }: Props) {
  const logRef = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  const lastCount = useRef(items.length)
  const [unseen, setUnseen] = useState(false)

  const { byMessage, unanchored } = useMemo(() => {
    const ids = new Set(items.map((i) => i.id))
    const map = new Map<string, GuestCaseSummary[]>()
    const loose: GuestCaseSummary[] = []
    for (const c of cases) {
      if (c.anchor_message_id && ids.has(c.anchor_message_id)) {
        const list = map.get(c.anchor_message_id) ?? []
        list.push(c)
        map.set(c.anchor_message_id, list)
      } else {
        loose.push(c)
      }
    }
    return { byMessage: map, unanchored: loose }
  }, [cases, items])

  useLayoutEffect(() => {
    const el = logRef.current
    if (!el) return
    if (stick.current) el.scrollTop = el.scrollHeight
    else if (items.length > lastCount.current) setUnseen(true)
    lastCount.current = items.length
  }, [items, cases, typing])

  const jumpToLatest = () => {
    const el = logRef.current
    if (el) el.scrollTop = el.scrollHeight
    stick.current = true
    setUnseen(false)
  }

  const onScroll = () => {
    const el = logRef.current
    if (!el) return
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < STICK_PX
    stick.current = near
    if (near) setUnseen(false)
  }

  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <div
        ref={logRef}
        onScroll={onScroll}
        role="log"
        aria-live="polite"
        aria-label={t(lang, 'chat.log')}
        className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-6"
      >
        {items.map((item, i) => {
          const prev = i > 0 ? items[i - 1] : undefined
          const next = items[i + 1]
          const joined = item.role === 'human' && prev?.role !== 'human'
          const showSender = !prev || prev.role !== item.role || joined
          const showTime = !next || next.role !== item.role
          return (
            <div key={item.id} className={cn('flex flex-col', showSender && prev && 'mt-4')}>
              {joined && (
                <p className="t-mono-12uc my-2 text-center text-muted-foreground">{t(lang, 'guest.humanJoined')}</p>
              )}
              <Bubble
                item={item}
                attachedCases={byMessage.get(item.id) ?? []}
                lang={lang}
                showSender={showSender}
                showTime={showTime}
                ticketId={ticketId}
                onRetry={() => onRetry(item)}
              />
            </div>
          )
        })}
        {unanchored.map((c) => (
          <CaseSummaryCard key={c.id} summary={c} lang={lang} ticketId={ticketId} />
        ))}
        {typing && <TypingIndicator lang={lang} slow={slow} />}
      </div>
      {unseen && (
        <Button variant="primary" onClick={jumpToLatest} className="absolute bottom-3 left-1/2 -translate-x-1/2 shadow-md">
          {t(lang, 'chat.newMessages')}
        </Button>
      )}
    </div>
  )
}
