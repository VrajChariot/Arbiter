import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'

import {
  type ConsoleMessage,
  type ConversationDetail,
  type LinkedTicket,
  type QueueItem,
  consoleQueue,
  conversationContext,
  getConversation,
  nudgeAgent,
  release,
  sendHumanMessage,
  simulateFieldReply,
  takeover,
} from '@/client'
import { Button } from '@/components/ui/button'
import { Chip } from '@/components/ui/chip'
import { ApiError, errorMessage } from '@/lib/api'
import { useLiveEvents } from '@/lib/live'
import { type StringKey, t } from '@/lib/i18n'
import { cn } from '@/lib/utils'

/** Staff chrome is English for G1, matching the board. */
const LANG = 'en'

/** Every console query shares this prefix; any console push invalidates it. */
const consoleKeys = {
  all: ['console'] as const,
  queue: () => ['console', 'queue'] as const,
  detail: (id: string) => ['console', 'detail', id] as const,
  context: (id: string) => ['console', 'context', id] as const,
}

function tx(key: StringKey, vars?: Record<string, string>): string {
  return t(LANG, key, vars)
}

export function ConsolePage() {
  const qc = useQueryClient()
  const [selected, setSelected] = useState<string | null>(null)

  useLiveEvents('staff', () => {
    void qc.invalidateQueries({ queryKey: consoleKeys.all })
  })

  const queue = useQuery({
    queryKey: consoleKeys.queue(),
    queryFn: async () => (await consoleQueue({ throwOnError: true })).data.items,
  })
  const items = queue.data ?? []
  const activeId = selected ?? items[0]?.conversation_id ?? null

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(240px,300px)_1fr_minmax(240px,300px)]">
      <QueuePane items={items} activeId={activeId} onSelect={setSelected} loading={queue.isPending} />
      {activeId ? (
        <ConversationPane key={activeId} conversationId={activeId} />
      ) : (
        <p className="t-display-20 py-12 text-center text-foreground/70">{tx('console.empty')}</p>
      )}
      {activeId ? <ContextPane conversationId={activeId} /> : <div />}
    </div>
  )
}

function QueuePane({
  items,
  activeId,
  onSelect,
  loading,
}: {
  items: QueueItem[]
  activeId: string | null
  onSelect: (id: string) => void
  loading: boolean
}) {
  return (
    <section aria-label={tx('console.queue')} className="flex flex-col gap-2">
      <h2 className="t-sans-12uc text-foreground/70">{tx('console.queue')}</h2>
      {loading && <p className="t-sans-14 text-foreground/70">…</p>}
      {!loading && items.length === 0 && (
        <p className="t-sans-14 rounded-card border border-dashed border-border p-4 text-foreground/70">
          {tx('console.empty')}
        </p>
      )}
      {items.map((item) => (
        <button
          key={item.conversation_id}
          type="button"
          onClick={() => onSelect(item.conversation_id)}
          className={cn(
            'rounded-card border border-border bg-card p-3 text-left',
            item.conversation_id === activeId && 'ring-2 ring-inset ring-border',
          )}
        >
          <div className="t-sans-14 font-medium text-foreground">
            {item.guest_name ?? tx('console.unknownGuest')}
            {item.unit_name ? ` · ${item.unit_name}` : ''}
          </div>
          <div className="mt-1 flex flex-wrap gap-1">
            {item.owner === 'human' ? (
              <Chip tone="info">{item.owner_user_id ? tx('console.humanOwned') : tx('console.needsOwner')}</Chip>
            ) : null}
            {item.chips.map((chip) => (
              <Chip key={chip} tone="warn">
                {chip}
              </Chip>
            ))}
          </div>
          {item.last_text && <p className="t-sans-12 mt-1 truncate text-foreground/70">{item.last_text}</p>}
        </button>
      ))}
    </section>
  )
}

function ConversationPane({ conversationId }: { conversationId: string }) {
  const qc = useQueryClient()
  const [text, setText] = useState('')
  const [nudgeText, setNudgeText] = useState('')
  const [picked, setPicked] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)

  const detail = useQuery({
    queryKey: consoleKeys.detail(conversationId),
    queryFn: async () =>
      (await getConversation({ path: { conversation_id: conversationId }, throwOnError: true })).data,
  })

  const refresh = () => qc.invalidateQueries({ queryKey: consoleKeys.all })
  const fail = (err: unknown) => setError(errorMessage(err, tx('console.error')))

  const takeoverMut = useMutation({
    mutationFn: () => takeover({ path: { conversation_id: conversationId }, throwOnError: true }),
    onSuccess: () => {
      setError(null)
      void refresh()
    },
    onError: fail,
  })
  const releaseMut = useMutation({
    mutationFn: () => release({ path: { conversation_id: conversationId }, throwOnError: true }),
    onSuccess: () => {
      setError(null)
      void refresh()
    },
    onError: fail,
  })
  const nudgeMut = useMutation({
    mutationFn: () =>
      nudgeAgent({
        path: { conversation_id: conversationId },
        body: { text: nudgeText.trim() },
        throwOnError: true,
      }),
    onSuccess: () => {
      setNudgeText('')
      setError(null)
      void refresh()
    },
    onError: fail,
  })
  const sendMut = useMutation({
    mutationFn: () => {
      const suggestion = detail.data?.suggestion
      const option = picked !== null ? suggestion?.options[picked] : undefined
      return sendHumanMessage({
        path: { conversation_id: conversationId },
        body: {
          text: text.trim(),
          suggestion_id: suggestion && !suggestion.outcome ? suggestion.id : null,
          option_index: option ? picked : null,
        },
        throwOnError: true,
      })
    },
    onSuccess: () => {
      setText('')
      setPicked(null)
      setError(null)
      void refresh()
    },
    onError: fail,
  })

  if (detail.isPending) return <p className="t-sans-14 text-foreground/70">…</p>
  if (detail.isError || !detail.data) {
    return <p className="t-sans-14 text-foreground/70">{tx('console.error')}</p>
  }
  const conv: ConversationDetail = detail.data
  const suggestion = conv.suggestion && !conv.suggestion.outcome ? conv.suggestion : null
  const mine = conv.me_owns
  const ownedByOther = conv.owner === 'human' && !mine
  const busy = takeoverMut.isPending || releaseMut.isPending || sendMut.isPending || nudgeMut.isPending

  return (
    <section aria-label={tx('console.conversation')} className="flex min-w-0 flex-col gap-3">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="t-sans-14 text-foreground">
          <span className="font-medium">{conv.guest_name ?? tx('console.unknownGuest')}</span>
          {conv.unit_name ? ` · ${conv.unit_name}` : ''}
          {conv.owner === 'human' && conv.owner_name ? (
            <span className="text-foreground/70"> · {tx('console.handledBy', { name: conv.owner_name })}</span>
          ) : null}
        </div>
        <div className="flex gap-2">
          {mine ? (
            <Button variant="secondary" onClick={() => releaseMut.mutate()} disabled={busy}>
              {tx('console.release')}
            </Button>
          ) : (
            <Button variant="primary" onClick={() => takeoverMut.mutate()} disabled={busy || ownedByOther}>
              {tx('console.takeover')}
            </Button>
          )}
        </div>
      </header>

      {error && <p className="t-sans-14 text-foreground">{error}</p>}

      <Transcript messages={conv.messages} />

      {suggestion && mine && (
        <div className="flex flex-col gap-2" aria-label={tx('console.suggestions')}>
          <span className="t-sans-12uc text-foreground/70">{tx('console.suggestions')}</span>
          <div className="flex flex-wrap gap-2">
            {suggestion.options.map((option, index) => (
              <button
                key={`${index}-${option.chip}`}
                type="button"
                title={option.reason ?? undefined}
                onClick={() => {
                  setText(option.text)
                  setPicked(index)
                }}
                className={cn(
                  'rounded-card border border-border bg-background p-2 text-left t-sans-12 text-foreground',
                  picked === index && 'ring-2 ring-inset ring-border',
                )}
              >
                <span className="font-medium">{option.chip}</span>
                <span className="block text-foreground/70">{option.text}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {mine ? (
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            if (text.trim()) sendMut.mutate()
          }}
        >
          <textarea
            aria-label={tx('console.composer')}
            value={text}
            onChange={(event) => {
              setText(event.target.value)
            }}
            rows={3}
            className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
            placeholder={tx('console.composerPlaceholder')}
          />
          <div className="flex justify-end">
            <Button type="submit" variant="primary" disabled={busy || !text.trim()}>
              {tx('console.send')}
            </Button>
          </div>
        </form>
      ) : (
        <p className="t-sans-14 text-foreground/70">{tx('console.takeFirst')}</p>
      )}

      {mine && (
        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault()
            if (nudgeText.trim()) nudgeMut.mutate()
          }}
        >
          <input
            aria-label={tx('console.nudge')}
            value={nudgeText}
            onChange={(event) => setNudgeText(event.target.value)}
            maxLength={500}
            className="t-sans-14 flex-1 rounded-card border border-border bg-background p-2 text-foreground"
            placeholder={tx('console.nudgePlaceholder')}
          />
          <Button type="submit" variant="secondary" disabled={busy || !nudgeText.trim()}>
            {tx('console.nudge')}
          </Button>
        </form>
      )}
    </section>
  )
}

function Transcript({ messages }: { messages: ConsoleMessage[] }) {
  return (
    <ol className="flex max-h-[60vh] flex-col gap-2 overflow-y-auto" aria-label={tx('console.transcript')}>
      {messages.map((message) => (
        <li
          key={message.id}
          className={cn(
            'rounded-card border border-border p-2 t-sans-14',
            message.private ? 'border-dashed text-foreground/70' : 'bg-card text-foreground',
            message.role === 'guest' && 'mr-8',
            message.role !== 'guest' && 'ml-8',
          )}
        >
          <div className="t-sans-12uc text-foreground/70">
            {message.private ? tx('console.private') : tx(`console.role.${message.role}` as StringKey)}
            {message.channel === 'voice' ? ` · ${tx('console.voice')}` : ''}
          </div>
          <p className="whitespace-pre-wrap">{message.text}</p>
        </li>
      ))}
    </ol>
  )
}

function ContextPane({ conversationId }: { conversationId: string }) {
  const context = useQuery({
    queryKey: consoleKeys.context(conversationId),
    queryFn: async () =>
      (await conversationContext({ path: { conversation_id: conversationId }, throwOnError: true })).data,
  })
  if (context.isPending) return <p className="t-sans-14 text-foreground/70">…</p>
  if (context.isError || !context.data) {
    const notFound = context.error instanceof ApiError && context.error.status === 404
    return <p className="t-sans-14 text-foreground/70">{notFound ? tx('console.notFound') : tx('console.error')}</p>
  }
  const data = context.data
  return (
    <aside aria-label={tx('console.context')} className="flex flex-col gap-3 t-sans-14">
      <h2 className="t-sans-12uc text-foreground/70">{tx('console.context')}</h2>
      <div className="rounded-card border border-border bg-card p-3">
        <div className="font-medium text-foreground">{data.guest.name ?? tx('console.unknownGuest')}</div>
        {data.guest.email && <div className="text-foreground/70">{data.guest.email}</div>}
        {data.guest.phone && <div className="text-foreground/70">{data.guest.phone}</div>}
      </div>
      {data.unit && (
        <div className="rounded-card border border-border bg-card p-3">
          <div className="font-medium text-foreground">{data.unit.name}</div>
          {data.unit.address && <div className="text-foreground/70">{data.unit.address}</div>}
          {data.unit.access_notes && <div className="text-foreground/70">{data.unit.access_notes}</div>}
        </div>
      )}
      <div className="text-foreground/70">
        {data.check_in ?? '—'} → {data.check_out ?? '—'}
      </div>
      <div className="flex flex-col gap-2">
        <span className="t-sans-12uc text-foreground/70">{tx('console.tickets')}</span>
        {data.tickets.length === 0 && <p className="text-foreground/70">{tx('console.noTickets')}</p>}
        {data.tickets.map((ticket) => (
          <TicketCard key={ticket.id} ticket={ticket} />
        ))}
      </div>
    </aside>
  )
}

function TicketCard({ ticket }: { ticket: LinkedTicket }) {
  const qc = useQueryClient()
  const [note, setNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const simulate = useMutation({
    mutationFn: async (kind: 'fixed' | 'cannot_fix') =>
      (
        await simulateFieldReply({
          path: { ticket_id: ticket.id },
          body: { kind, note: note.trim() },
          throwOnError: true,
        })
      ).data,
    onSuccess: () => {
      setNote('')
      setError(null)
      void qc.invalidateQueries({ queryKey: consoleKeys.all })
    },
    onError: (err) => setError(errorMessage(err, tx('console.error'))),
  })
  return (
    <div className="flex flex-col gap-2 rounded-card border border-border bg-background p-2">
      <div className="text-foreground">
        ARB-{ticket.number} · {ticket.title}
      </div>
      <div className="text-foreground/70">
        {ticket.status} · {ticket.priority}
      </div>
      <div className="flex flex-col gap-2 border-t border-border pt-2">
        <span className="t-sans-12uc text-foreground/70">{tx('console.simulate')}</span>
        <input
          aria-label={tx('console.simulateNote')}
          value={note}
          onChange={(event) => setNote(event.target.value)}
          placeholder={tx('console.simulateNote')}
          className="t-sans-14 rounded-card border border-border bg-card p-2 text-foreground"
        />
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" disabled={simulate.isPending} onClick={() => simulate.mutate('fixed')}>
            {tx('console.simulateFixed')}
          </Button>
          <Button variant="secondary" disabled={simulate.isPending} onClick={() => simulate.mutate('cannot_fix')}>
            {tx('console.simulateCannotFix')}
          </Button>
        </div>
        {error && <p className="text-foreground">{error}</p>}
      </div>
    </div>
  )
}
