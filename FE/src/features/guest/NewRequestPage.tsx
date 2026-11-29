import { useCallback, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router'
import { guestMeOptions, guestTicketOptions } from '@/client/@tanstack/react-query.gen'
import { startGuestRequest } from '@/client/sdk.gen'
import type { GuestTurnResult } from '@/client/types.gen'
import { cn } from '@/lib/utils'
import { browserLang, guestLang, t, type Lang } from '@/lib/i18n'
import { useSessionEnds } from './guestSession'
import { ThreadView } from './ThreadView'

const CROSS_FADE_MS = 200

/**
 * Starts a request. The first reply that opens a ticket cross-fades the header
 * from "New request" to the ticket's title, then replaces the URL with the thread.
 * A reply merged into an open request moves the guest there with a notice.
 */
export function NewRequestPage() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const me = useQuery({ ...guestMeOptions(), retry: false })
  const lang: Lang = me.data ? guestLang(me.data.language) : browserLang()
  const firstName = me.data?.guest_name.split(' ')[0] ?? ''
  const endSession = useSessionEnds(undefined)

  const draftRef = useRef<string | undefined>(undefined)
  const [draftId, setDraftId] = useState<string | undefined>(undefined)
  const [headline, setHeadline] = useState<{ title: string; number: number } | null>(null)

  const send = useCallback(async (text: string, channel: 'chat' | 'voice'): Promise<GuestTurnResult> => {
    const res = await startGuestRequest({
      body: { text, channel, draft_conversation_id: draftRef.current ?? null },
      throwOnError: true,
    })
    if (!draftRef.current) {
      draftRef.current = res.data.conversation_id
      setDraftId(res.data.conversation_id)
    }
    return res.data
  }, [])

  const openTicket = useCallback(
    async (ticketId: string) => {
      let next: { title: string; number: number } | null = null
      try {
        const thread = await queryClient.fetchQuery(guestTicketOptions({ path: { ticket_id: ticketId } }))
        next = { title: thread.ticket.title, number: thread.ticket.number }
      } catch {
        next = null
      }
      if (next) {
        setHeadline(next)
        const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true
        if (!reducedMotion) {
          await new Promise<void>((resolve) => setTimeout(resolve, CROSS_FADE_MS))
        }
      }
      navigate(`/guest/support/${ticketId}`, { replace: true })
    },
    [navigate, queryClient],
  )

  const onTurn = useCallback(
    (result: GuestTurnResult) => {
      if (!result.ticket_id) return
      if (result.merged) {
        navigate(`/guest/support/${result.ticket_id}`, { replace: true, state: { merged: true } })
        return
      }
      void openTicket(result.ticket_id)
    },
    [navigate, openTicket],
  )

  const hasHeadline = headline !== null
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex flex-col gap-2 border-b border-border p-4 sm:p-6">
        <Link
          to="/guest/support"
          className="t-sans-14 self-start rounded-md text-foreground/70 outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          ‹ {t(lang, 'guestportal.nav.support')}
        </Link>
        <h1 className="grid">
          <span
            aria-hidden={hasHeadline || undefined}
            className={cn(
              't-display-20 col-start-1 row-start-1 transition-opacity duration-200 motion-reduce:transition-none',
              hasHeadline ? 'opacity-0' : 'opacity-100',
            )}
          >
            {t(lang, 'guestportal.support.new')}
          </span>
          <span
            className={cn(
              't-display-20 col-start-1 row-start-1 min-w-0 text-balance transition-opacity duration-200 motion-reduce:transition-none',
              hasHeadline ? 'opacity-100' : 'opacity-0',
            )}
          >
            {headline?.title ?? ''}
          </span>
        </h1>
        <span
          className={cn(
            't-mono-12uc text-foreground/70 transition-opacity duration-200 motion-reduce:transition-none',
            hasHeadline ? 'opacity-100' : 'opacity-0',
          )}
        >
          {headline ? `ARB-${headline.number}` : ''}
        </span>
      </header>
      <ThreadView
        lang={lang}
        messages={[]}
        cases={[]}
        conversationId={draftId}
        humanOwned={false}
        greeting={t(lang, 'guestportal.new.greeting', { name: firstName })}
        placeholder={t(lang, 'guestportal.new.placeholder')}
        send={send}
        onTurn={onTurn}
        onChanged={() => undefined}
        onUnauthorized={endSession}
      />
    </div>
  )
}
