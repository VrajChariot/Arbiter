import { useLayoutEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { t, type Lang } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import type { ChatItem } from './messages'

/** Within this distance of the bottom the log follows new messages; further up it shows a pill instead. */
const STICK_PX = 80

type Props = {
  items: ChatItem[]
  lang: Lang
  typing: boolean
  slow: boolean
  onRetry: (item: ChatItem) => void
}

function timeOf(iso: string, lang: Lang): string {
  return new Intl.DateTimeFormat(lang === 'de' ? 'de-DE' : 'en-GB', { hour: '2-digit', minute: '2-digit' }).format(
    new Date(iso),
  )
}

function Bubble({
  item,
  lang,
  showSender,
  showTime,
  onRetry,
}: {
  item: ChatItem
  lang: Lang
  showSender: boolean
  showTime: boolean
  onRetry: () => void
}) {
  const isGuest = item.role === 'guest'
  const sender = item.role === 'agent' ? t(lang, 'guest.sender.agent') : t(lang, 'guest.sender.human')
  const tone = isGuest
    ? 'max-w-[75%] rounded-bl-md bg-background-secondary text-text-default'
    : item.role === 'agent'
      ? 'max-w-[75%] rounded-br-md bg-background-inverse text-text-inverse'
      : 'max-w-[75%] rounded-br-md bg-background-highlight text-text-static-dark'

  return (
    <div className={cn('flex flex-col', isGuest ? 'items-start' : 'items-end')}>
      {showSender && !isGuest && <span className="t-sans-12 mb-1 px-1 text-muted-foreground">{sender}</span>}
      <div
        className={cn(
          'rounded-card px-4 py-3 break-words whitespace-pre-wrap [overflow-wrap:anywhere] t-sans-14',
          tone,
          item.local === 'sending' && 'opacity-60',
        )}
      >
        {item.text}
        {item.kind === 'emergency' && (
          <a
            href="tel:112"
            className="mt-3 flex min-h-11 items-center justify-center rounded-md bg-destructive px-4 t-sans-14 font-medium text-white"
          >
            {t(lang, 'chat.call112')}
          </a>
        )}
      </div>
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
    <div className="mt-4 flex flex-col items-end" role="status">
      <span className="inline-flex gap-1.5 rounded-card rounded-br-md bg-background-inverse px-4 py-3 text-text-inverse">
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

export function MessageList({ items, lang, typing, slow, onRetry }: Props) {
  const logRef = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  const lastCount = useRef(items.length)
  const [unseen, setUnseen] = useState(false)

  useLayoutEffect(() => {
    const el = logRef.current
    if (!el) return
    if (stick.current) el.scrollTop = el.scrollHeight
    else if (items.length > lastCount.current) setUnseen(true)
    lastCount.current = items.length
  }, [items, typing])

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
              <Bubble item={item} lang={lang} showSender={showSender} showTime={showTime} onRetry={() => onRetry(item)} />
            </div>
          )
        })}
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
