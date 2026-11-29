import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState, type KeyboardEvent } from 'react'

import {
  type ConsoleMessage,
  type ConversationDetail,
  handBackTicket,
  sendTicketMessage,
  steerAgent,
  takeoverTicket,
} from '@/client'
import { Button } from '@/components/ui/button'
import { Popover } from '@/components/ui/popover'
import { ticketKeys } from '@/features/board/queries'
import { errorMessage } from '@/lib/api'
import { type StringKey, t } from '@/lib/i18n'
import { cn } from '@/lib/utils'

const ROLE_LABEL: Record<string, StringKey> = {
  guest: 'ticket.role.guest',
  agent: 'ticket.role.agent',
  human: 'ticket.role.human',
  system: 'ticket.role.system',
}

/** Staff chrome is English for now, matching the board. */
const LANG = 'en'

type Audience = 'guest' | 'agent'

type Learn = { question: string; answer: string }

/** The ticket's chat: owner bar, transcript, suggestions and the composer. Only the owner may reply to the guest. */
export function ConversationPanel({
  ticketId,
  conversation,
  closed,
}: {
  ticketId: string
  conversation: ConversationDetail
  closed: boolean
}) {
  const qc = useQueryClient()
  const [audience, setAudience] = useState<Audience>('guest')
  const [text, setText] = useState('')
  const [picked, setPicked] = useState<number | null>(null)
  const [learnOn, setLearnOn] = useState(false)
  const [learnQuestion, setLearnQuestion] = useState('')
  const [learnAnswer, setLearnAnswer] = useState<string | null>(null)
  const [handBackOpen, setHandBackOpen] = useState(false)
  const [handBackNote, setHandBackNote] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const mine = conversation.me_owns
  const ownedByOther = !mine && conversation.owner === 'human' && conversation.owner_name != null
  const agentOwns = !mine && !ownedByOther && !closed
  const effective: Audience = mine ? audience : 'agent'
  const suggestion = conversation.suggestion && !conversation.suggestion.outcome ? conversation.suggestion : null
  const lastGuestText = [...conversation.messages].reverse().find((message) => message.role === 'guest')?.text ?? ''
  const answer = learnAnswer ?? text
  const learnValid = !learnOn || (learnQuestion.trim() !== '' && answer.trim() !== '')

  const refresh = () => qc.invalidateQueries({ queryKey: ticketKeys.all })
  const fail = (err: unknown) => setError(errorMessage(err, t(LANG, 'ticket.error')))
  const succeed = () => {
    setError(null)
    void refresh()
  }

  const takeoverMut = useMutation({
    mutationFn: () => takeoverTicket({ path: { ticket_id: ticketId }, throwOnError: true }),
    onSuccess: () => {
      setNotice(null)
      succeed()
    },
    onError: fail,
  })
  const handBackMut = useMutation({
    mutationFn: () =>
      handBackTicket({ path: { ticket_id: ticketId }, body: { note: handBackNote.trim() }, throwOnError: true }),
    onSuccess: () => {
      setHandBackOpen(false)
      setHandBackNote('')
      setNotice(t(LANG, 'ticket.handBack.done'))
      succeed()
    },
    onError: fail,
  })
  const steerMut = useMutation({
    mutationFn: () => steerAgent({ path: { ticket_id: ticketId }, body: { text: text.trim() }, throwOnError: true }),
    onSuccess: () => {
      setText('')
      setNotice(null)
      succeed()
    },
    onError: fail,
  })
  const sendMut = useMutation({
    mutationFn: async (): Promise<Learn | null> => {
      const option = picked !== null ? suggestion?.options[picked] : undefined
      const learn = learnOn ? { question: learnQuestion.trim(), answer: answer.trim() } : null
      await sendTicketMessage({
        path: { ticket_id: ticketId },
        body: {
          text: text.trim(),
          suggestion_id: suggestion?.id ?? null,
          option_index: option ? picked : null,
          learn,
        },
        throwOnError: true,
      })
      return learn
    },
    onSuccess: (learn) => {
      setText('')
      setPicked(null)
      setLearnOn(false)
      setLearnQuestion('')
      setLearnAnswer(null)
      setNotice(learn ? t(LANG, 'agentctx.learn.saved', { unit: conversation.unit_name ?? '' }) : null)
      succeed()
    },
    onError: fail,
  })
  const busy = takeoverMut.isPending || handBackMut.isPending || steerMut.isPending || sendMut.isPending

  const audienceOptions: { value: Audience; label: string; disabled: boolean }[] = [
    { value: 'guest', label: t(LANG, 'ticket.audience.guest'), disabled: !mine },
    { value: 'agent', label: t(LANG, 'ticket.audience.agent'), disabled: false },
  ]
  const onAudienceKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    const other = audienceOptions.find((option) => option.value !== effective)
    if (other && !other.disabled) setAudience(other.value)
  }

  return (
    <section aria-label={t(LANG, 'ticket.tab.conversation')} className="flex min-w-0 flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-card bg-card p-3">
        <div className="t-sans-14 flex min-w-0 items-center gap-2 text-foreground">
          {agentOwns && (
            <span aria-hidden className="size-2.5 shrink-0 rounded-full bg-accent ring-1 ring-inset ring-foreground/20" />
          )}
          <span>
            {closed
              ? t(LANG, 'ticket.closedReadOnly')
              : agentOwns
              ? t(LANG, 'ticket.owner.agent')
              : t(LANG, 'ticket.owner.person', { name: conversation.owner_name ?? '' })}
          </span>
        </div>
        {agentOwns && (
          <Button variant="primary" onClick={() => takeoverMut.mutate()} disabled={busy}>
            {t(LANG, 'ticket.takeover')}
          </Button>
        )}
        {mine && !closed && (
          <Popover
            open={handBackOpen}
            onClose={() => setHandBackOpen(false)}
            label={t(LANG, 'ticket.handBack')}
            className="right-0 left-auto w-72"
            anchor={
              <Button
                variant="secondary"
                aria-expanded={handBackOpen}
                onClick={() => setHandBackOpen((open) => !open)}
                disabled={busy}
              >
                {t(LANG, 'ticket.handBack')}
              </Button>
            }
          >
            <label className="t-sans-14 flex flex-col gap-2 text-foreground">
              {t(LANG, 'ticket.handBack.note')}
              <textarea
                value={handBackNote}
                onChange={(event) => setHandBackNote(event.target.value)}
                maxLength={500}
                rows={3}
                className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
              />
            </label>
            <div className="flex justify-end">
              <Button variant="primary" onClick={() => handBackMut.mutate()} disabled={busy}>
                {t(LANG, 'ticket.handBack')}
              </Button>
            </div>
          </Popover>
        )}
      </div>

      {error && (
        <p role="alert" className="t-sans-14 text-foreground">
          {error}
        </p>
      )}
      {!error && notice && (
        <p role="status" className="t-sans-14 text-foreground/70">
          {notice}
        </p>
      )}

      <Transcript messages={conversation.messages} />

      {!ownedByOther && !closed && (
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault()
            if (!text.trim() || busy) return
            if (effective === 'agent') steerMut.mutate()
            else if (learnValid) sendMut.mutate()
          }}
        >
          <div role="radiogroup" aria-label={t(LANG, 'ticket.audience.label')} className="flex gap-2">
            {audienceOptions.map((option) => {
              const checked = effective === option.value
              return (
                <button
                  key={option.value}
                  type="button"
                  role="radio"
                  aria-checked={checked}
                  tabIndex={checked ? 0 : -1}
                  disabled={option.disabled}
                  onClick={() => setAudience(option.value)}
                  onKeyDown={onAudienceKey}
                  className={cn(
                    't-sans-14 flex-1 rounded-card border border-border px-3 py-2 text-left text-foreground',
                    'focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50',
                    checked
                      ? option.value === 'agent'
                        ? 'bg-accent text-accent-foreground'
                        : 'bg-card'
                      : 'bg-background',
                  )}
                >
                  {option.label}
                </button>
              )
            })}
          </div>
          {!mine && (
            <p className="t-sans-12 text-foreground/70">{t(LANG, 'ticket.audience.locked')}</p>
          )}
          {effective === 'agent' && (
            <p className="t-sans-12 text-foreground/70">{t(LANG, 'ticket.audience.agentHelp')}</p>
          )}

          {suggestion && mine && effective === 'guest' && (
            <div className="flex flex-col gap-2">
              <span className="t-sans-12uc text-foreground/70">{t(LANG, 'ticket.suggestions')}</span>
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
                      'focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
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

          <textarea
            aria-label={effective === 'agent' ? t(LANG, 'ticket.audience.agent') : t(LANG, 'ticket.audience.guest')}
            value={text}
            onChange={(event) => setText(event.target.value)}
            rows={3}
            placeholder={
              effective === 'agent' ? t(LANG, 'ticket.placeholder.agent') : t(LANG, 'ticket.placeholder.guest')
            }
            className={cn(
              't-sans-14 rounded-card border border-border p-2',
              effective === 'agent'
                ? 'bg-accent text-accent-foreground placeholder:text-accent-foreground/70'
                : 'bg-background text-foreground',
            )}
          />

          {mine && effective === 'guest' && (
            <div className="flex flex-col gap-2">
              <label className="t-sans-14 flex items-center gap-2 text-foreground">
                <input
                  type="checkbox"
                  checked={learnOn}
                  onChange={(event) => {
                    setLearnOn(event.target.checked)
                    if (event.target.checked) setLearnQuestion(lastGuestText)
                  }}
                  className="size-4"
                />
                {t(LANG, 'agentctx.learn.toggle', { unit: conversation.unit_name ?? '' })}
              </label>
              {learnOn && (
                <div className="flex flex-col gap-2 rounded-card bg-card p-3">
                  <p className="t-sans-12 text-foreground/70">{t(LANG, 'agentctx.learn.helper')}</p>
                  <label className="t-sans-14 flex flex-col gap-1 text-foreground">
                    {t(LANG, 'agentctx.learn.question')}
                    <input
                      value={learnQuestion}
                      onChange={(event) => setLearnQuestion(event.target.value)}
                      maxLength={300}
                      className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
                    />
                  </label>
                  <label className="t-sans-14 flex flex-col gap-1 text-foreground">
                    {t(LANG, 'agentctx.learn.answer')}
                    <textarea
                      value={answer}
                      onChange={(event) => setLearnAnswer(event.target.value)}
                      maxLength={1000}
                      rows={2}
                      className="t-sans-14 rounded-card border border-border bg-background p-2 text-foreground"
                    />
                  </label>
                </div>
              )}
            </div>
          )}

          <div className="flex justify-end">
            <Button
              type="submit"
              variant="primary"
              disabled={busy || !text.trim() || (effective === 'guest' && !learnValid)}
            >
              {t(LANG, 'ticket.send')}
            </Button>
          </div>
        </form>
      )}
    </section>
  )
}

function Transcript({ messages }: { messages: ConsoleMessage[] }) {
  return (
    <ol aria-label={t(LANG, 'ticket.transcript')} className="flex max-h-[60vh] flex-col gap-2 overflow-y-auto">
      {messages.map((message) =>
        message.private ? (
          <li key={message.id} className="t-sans-14 rounded-card bg-accent p-3 text-accent-foreground">
            <div className="t-sans-12uc">{t(LANG, 'ticket.note.label')}</div>
            <p className="whitespace-pre-wrap">{message.text}</p>
            <div className="t-sans-12 mt-1 text-accent-foreground/70">
              {message.consumed ? t(LANG, 'ticket.note.used') : t(LANG, 'ticket.note.pending')}
            </div>
          </li>
        ) : (
          <li
            key={message.id}
            className={cn(
              't-sans-14 rounded-card border border-border p-3 text-foreground',
              message.role === 'guest' ? 'mr-8 bg-background' : 'ml-8 bg-card',
            )}
          >
            <div className="t-sans-12uc text-foreground/70">
              {t(LANG, ROLE_LABEL[message.role] ?? 'ticket.role.system')}
              {message.channel === 'voice' ? ` · ${t(LANG, 'ticket.voice')}` : ''}
            </div>
            <p className="whitespace-pre-wrap">{message.text}</p>
          </li>
        ),
      )}
    </ol>
  )
}
