import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check, SendHorizontal } from 'lucide-react'
import { Fragment, useEffect, useRef, useState, type KeyboardEvent } from 'react'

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

const CLOCK = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit' })
const DAY = new Intl.DateTimeFormat('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })

type Audience = 'guest' | 'agent'

type Learn = { question: string; answer: string }

/**
 * The ticket's chat: who has it, the transcript, suggestions and the composer.
 * Only the owner may reply to the guest; anyone may leave the agent a note.
 */
export function ConversationPanel({
  ticketId,
  conversation,
  closed,
  active,
}: {
  ticketId: string
  conversation: ConversationDetail
  closed: boolean
  /** False while another tab is showing; the panel stays mounted so a draft survives. */
  active: boolean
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
  const onTextKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
    event.preventDefault()
    event.currentTarget.form?.requestSubmit()
  }

  const agentMode = effective === 'agent'
  const sendDisabled = busy || !text.trim() || (!agentMode && !learnValid)

  return (
    <section aria-label={t(LANG, 'ticket.tab.conversation')} className="mx-auto flex w-full max-w-3xl min-w-0 flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-card bg-card px-4 py-3">
        <div className="t-sans-14 flex min-w-0 items-center gap-2.5 text-foreground">
          <span
            aria-hidden
            className={cn(
              'size-2.5 shrink-0 rounded-full ring-1 ring-inset ring-foreground/20',
              agentOwns ? 'bg-accent' : 'bg-foreground',
            )}
          />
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

      <Transcript messages={conversation.messages} active={active} />

      {!ownedByOther && !closed && (
        <form
          className="sticky bottom-0 z-10 flex flex-col gap-3 bg-background pt-2 pb-4 before:pointer-events-none before:absolute before:inset-x-0 before:-top-6 before:h-6 before:bg-linear-to-t before:from-background before:to-transparent"
          onSubmit={(event) => {
            event.preventDefault()
            if (sendDisabled) return
            if (agentMode) steerMut.mutate()
            else sendMut.mutate()
          }}
        >
          {suggestion && mine && !agentMode && (
            <div className="flex flex-col gap-2">
              <span className="t-sans-12 text-foreground/70">{t(LANG, 'ticket.suggestions')}</span>
              <div className="-mx-1 flex gap-2 overflow-x-auto px-1 pb-1">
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
                      't-sans-12 flex w-64 shrink-0 flex-col gap-1.5 rounded-xl border border-border bg-background p-3 text-left text-foreground',
                      'focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
                      picked === index && 'bg-accent text-accent-foreground',
                    )}
                  >
                    <span className="font-medium">{option.chip}</span>
                    <span className={cn('line-clamp-2 leading-snug', picked === index ? 'opacity-80' : 'text-foreground/70')}>
                      {option.text}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div
            className={cn(
              'flex flex-col rounded-card border border-border transition-colors focus-within:ring-2 focus-within:ring-ring',
              agentMode ? 'bg-accent text-accent-foreground' : 'bg-card text-foreground',
            )}
          >
            <div role="radiogroup" aria-label={t(LANG, 'ticket.audience.label')} className="flex gap-1 p-2 pb-0">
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
                      't-sans-14 h-8 rounded-lg px-3 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50',
                      checked ? 'bg-background text-foreground shadow-sm' : 'opacity-70 hover:opacity-100',
                    )}
                  >
                    {option.label}
                  </button>
                )
              })}
            </div>

            <textarea
              aria-label={agentMode ? t(LANG, 'ticket.audience.agent') : t(LANG, 'ticket.audience.guest')}
              value={text}
              onChange={(event) => setText(event.target.value)}
              onKeyDown={onTextKey}
              rows={2}
              placeholder={agentMode ? t(LANG, 'ticket.placeholder.agent') : t(LANG, 'ticket.placeholder.guest')}
              className={cn(
                't-sans-14 field-sizing-content max-h-48 min-h-14 w-full resize-none bg-transparent px-4 py-3 outline-none',
                agentMode ? 'placeholder:text-accent-foreground/60' : 'placeholder:text-foreground/50',
              )}
            />

            {!agentMode && learnOn && (
              <div className="mx-2 mb-2 flex flex-col gap-2 rounded-xl bg-background p-3 text-foreground">
                <p className="t-sans-12 text-foreground/70">{t(LANG, 'agentctx.learn.helper')}</p>
                <label className="t-sans-14 flex flex-col gap-1">
                  {t(LANG, 'agentctx.learn.question')}
                  <input
                    value={learnQuestion}
                    onChange={(event) => setLearnQuestion(event.target.value)}
                    maxLength={300}
                    className="t-sans-14 rounded-lg border border-border bg-card p-2"
                  />
                </label>
                <label className="t-sans-14 flex flex-col gap-1">
                  {t(LANG, 'agentctx.learn.answer')}
                  <textarea
                    value={answer}
                    onChange={(event) => setLearnAnswer(event.target.value)}
                    maxLength={1000}
                    rows={2}
                    className="t-sans-14 rounded-lg border border-border bg-card p-2"
                  />
                </label>
              </div>
            )}

            <div className="flex items-center justify-between gap-3 px-4 pt-1 pb-3">
              {agentMode ? (
                <p className="t-sans-12 min-w-0 opacity-80">{t(LANG, 'ticket.audience.agentHelp')}</p>
              ) : (
                <label className="t-sans-14 flex min-w-0 items-center gap-2">
                  <input
                    type="checkbox"
                    checked={learnOn}
                    onChange={(event) => {
                      setLearnOn(event.target.checked)
                      if (event.target.checked) setLearnQuestion(lastGuestText)
                    }}
                    className="size-4 shrink-0"
                  />
                  <span className="min-w-0">{t(LANG, 'agentctx.learn.toggle', { unit: conversation.unit_name ?? '' })}</span>
                </label>
              )}
              <div className="flex shrink-0 items-center gap-3">
                <span className="t-sans-12 hidden opacity-60 xl:inline">{t(LANG, 'ticket.composer.hint')}</span>
                <Button type="submit" variant="primary" disabled={sendDisabled} className="h-9">
                  {t(LANG, 'ticket.send')}
                  <SendHorizontal aria-hidden className="size-4" />
                </Button>
              </div>
            </div>
          </div>

          {!mine && <p className="t-sans-12 text-foreground/70">{t(LANG, 'ticket.audience.locked')}</p>}
        </form>
      )}
    </section>
  )
}

const kindOf = (message: ConsoleMessage) => (message.private ? 'note' : message.role)

/** Jump to the latest message when the tab opens; then follow new ones only while the reader is near the end. */
function useStickToLatest(count: number, active: boolean) {
  const opened = useRef(false)
  useEffect(() => {
    if (!active) {
      opened.current = false
      return
    }
    const page = document.documentElement
    const nearEnd = page.scrollHeight - window.scrollY - window.innerHeight < 280
    if (!opened.current || nearEnd) {
      window.scrollTo({ top: page.scrollHeight, behavior: opened.current ? 'smooth' : 'instant' })
    }
    opened.current = true
  }, [count, active])
}

function Transcript({ messages, active }: { messages: ConsoleMessage[]; active: boolean }) {
  useStickToLatest(messages.length, active)

  if (messages.length === 0) {
    return <p className="t-sans-14 py-10 text-center text-foreground/70">{t(LANG, 'ticket.transcript.empty')}</p>
  }

  return (
    <ol aria-label={t(LANG, 'ticket.transcript')} role="log" className="flex flex-col gap-1 pt-2">
      {messages.map((message, index) => {
        const previous = messages[index - 1]
        const newDay = !previous || DAY.format(new Date(previous.at)) !== DAY.format(new Date(message.at))
        const newSpeaker = newDay || kindOf(previous) !== kindOf(message)
        return (
          <Fragment key={message.id}>
            {newDay && (
              <li className="t-sans-12 py-3 text-center text-foreground/70" aria-hidden>
                {DAY.format(new Date(message.at))}
              </li>
            )}
            <Bubble message={message} showSender={newSpeaker} />
          </Fragment>
        )
      })}
    </ol>
  )
}

function Bubble({ message, showSender }: { message: ConsoleMessage; showSender: boolean }) {
  if (message.role === 'system' && !message.private) {
    return <li className="t-sans-12 py-2 text-center text-foreground/70">{message.text}</li>
  }

  const note = Boolean(message.private)
  const fromGuest = message.role === 'guest' && !note
  const sender = note ? t(LANG, 'ticket.note.label') : t(LANG, ROLE_LABEL[message.role] ?? 'ticket.role.system')
  const voice = message.channel === 'voice' ? t(LANG, 'ticket.voice') : null

  return (
    <li className={cn('flex flex-col', fromGuest ? 'items-start' : 'items-end', showSender && 'mt-3')}>
      {showSender && (
        <div className="t-sans-12 mb-1.5 flex items-center gap-2 px-1 text-foreground/70">
          {message.role === 'agent' && !note && (
            <span aria-hidden className="size-2 rounded-full bg-accent ring-1 ring-inset ring-foreground/20" />
          )}
          <span className="font-medium text-foreground">{sender}</span>
          {voice && <span>{voice}</span>}
          <time dateTime={message.at}>{CLOCK.format(new Date(message.at))}</time>
        </div>
      )}
      <div
        className={cn(
          't-sans-14 max-w-[85%] rounded-card px-4 py-2.5 wrap-break-word',
          fromGuest && 'rounded-bl-md bg-card text-foreground',
          !fromGuest && 'rounded-br-md',
          !note && message.role === 'agent' && 'bg-background text-foreground ring-1 ring-inset ring-border',
          !note && message.role === 'human' && 'bg-primary text-primary-foreground',
          note && 'bg-accent text-accent-foreground',
        )}
      >
        <p className="whitespace-pre-wrap">{message.text}</p>
        {note && (
          <p className="t-sans-12 mt-1.5 flex items-center gap-1 opacity-70">
            {message.consumed && <Check aria-hidden className="size-3" />}
            {message.consumed ? t(LANG, 'ticket.note.used') : t(LANG, 'ticket.note.pending')}
          </p>
        )}
      </div>
    </li>
  )
}
