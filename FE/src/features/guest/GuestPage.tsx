import { useCallback, useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { guestConversation, sendGuestMessage } from '@/client/sdk.gen'
import type { ChatMessage, GuestCaseSummary } from '@/client/types.gen'
import { isUnauthorized } from '@/lib/api'
import { browserLang, guestLang, t } from '@/lib/i18n'
import { cn } from '@/lib/utils'
import { useLiveEvents } from '@/lib/live'
import { Composer } from './Composer'
import { InvalidLinkCard } from './InvalidLinkCard'
import { MessageList } from './MessageList'
import { VoicePanel } from './voice/VoicePanel'
import { mergeMessages, newLocalId, type ChatItem } from './messages'

/** After this long without a reply the typing line adds a "taking longer" note. */
const SLOW_MS = 8000

const guestConversationKey = ['guest', 'conversation'] as const

export function GuestPage() {
  const queryClient = useQueryClient()
  const conversation = useQuery({
    queryKey: guestConversationKey,
    queryFn: async () => (await guestConversation({ throwOnError: true })).data,
    retry: false,
  })
  const [revoked, setRevoked] = useState(false)
  // Socket pushes, optimistic guest bubbles, and failed sends. Merged with the fetched history in `items`.
  const [local, setLocal] = useState<ChatItem[]>([])
  const [liveCases, setLiveCases] = useState<GuestCaseSummary[] | null>(null)
  const [inFlight, setInFlight] = useState(0)
  const [slow, setSlow] = useState(false)
  const [tab, setTab] = useState<'chat' | 'call'>('chat')

  useLiveEvents(
    'guest',
    (event) => {
      if (event.type === 'cases' && Array.isArray(event.cases)) {
        setLiveCases(event.cases as GuestCaseSummary[])
        return
      }
      if (event.type !== 'message') return
      const incoming = event.message as ChatMessage
      setLocal((prev) =>
        mergeMessages(
          // The guest's own optimistic bubble is replaced by the server copy arriving on the socket.
          prev.filter((i) => !(i.local === 'sending' && incoming.role === 'guest' && i.text === incoming.text)),
          [incoming],
        ),
      )
      // A team member joining or replying changes ownership; the conversation query carries it.
      void queryClient.invalidateQueries({ queryKey: guestConversationKey })
    },
    () => setRevoked(true),
    () => {
      setLiveCases(null)
      void queryClient.invalidateQueries({ queryKey: guestConversationKey })
    },
  )

  useEffect(() => {
    if (inFlight === 0) return
    const timer = setTimeout(() => setSlow(true), SLOW_MS)
    return () => clearTimeout(timer)
  }, [inFlight])

  const send = useCallback(async (text: string, tempId?: string, channel: 'chat' | 'voice' = 'chat') => {
    const id = tempId ?? newLocalId()
    setSlow(false)
    setLocal((prev) => mergeMessages(prev, [{ id, role: 'guest', text, at: new Date().toISOString(), local: 'sending' }]))
    setInFlight((n) => n + 1)
    try {
      const res = (await sendGuestMessage({ body: { text, channel }, throwOnError: true })).data
      setLocal((prev) =>
        mergeMessages(prev.filter((i) => i.id !== id), res.reply ? [res.message, res.reply] : [res.message]),
      )
      if (res.cases) setLiveCases(res.cases)
    } catch (error) {
      if (isUnauthorized(error)) {
        setRevoked(true)
        return
      }
      setLocal((prev) => prev.map((i) => (i.id === id ? { ...i, local: 'failed' } : i)))
    } finally {
      setInFlight((n) => n - 1)
    }
  }, [])

  const data = conversation.data
  const items = useMemo(() => mergeMessages(data?.messages ?? [], local), [data, local])
  const cases = liveCases ?? data?.cases ?? []

  if (revoked || isUnauthorized(conversation.error)) return <InvalidLinkCard />

  if (!data && conversation.isError) {
    const lang = browserLang()
    return (
      <div className="flex flex-1 flex-col items-start gap-4 p-6">
        <p role="alert" className="t-sans-14">
          {t(lang, 'error.generic')}
        </p>
        <Button variant="secondary" onClick={() => void conversation.refetch()}>
          {t(lang, 'tryAgain')}
        </Button>
      </div>
    )
  }

  if (!data) {
    return (
      <div className="flex flex-1 flex-col gap-3 p-6" aria-busy="true">
        <Skeleton className="h-12 w-3/4" />
        <Skeleton className="ml-auto h-12 w-2/3" />
        <Skeleton className="h-12 w-1/2" />
      </div>
    )
  }

  const lang = guestLang(data.reservation.language)
  const greeting: ChatItem = {
    id: 'greeting',
    role: 'agent',
    text: t(lang, 'guest.greeting', {
      name: data.reservation.guest_first_name,
      unit: data.reservation.unit_name,
    }),
    at: new Date(conversation.dataUpdatedAt).toISOString(),
  }
  const shown = [greeting, ...items]
  const pendingTexts = local.filter((i) => i.local === 'sending').map((i) => i.text)

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div role="tablist" className="flex gap-2 px-4 pt-3">
        <Button
          role="tab"
          aria-selected={tab === 'chat'}
          variant={tab === 'chat' ? 'primary' : 'secondary'}
          onClick={() => setTab('chat')}
        >
          {t(lang, 'guest.tab.chat')}
        </Button>
        <Button
          role="tab"
          aria-selected={tab === 'call'}
          variant={tab === 'call' ? 'primary' : 'secondary'}
          onClick={() => setTab('call')}
        >
          {t(lang, 'guest.tab.call')}
        </Button>
      </div>
      {tab === 'chat' && (
        <div className="flex min-h-0 flex-1 flex-col">
          <MessageList
            items={shown}
            cases={cases}
            lang={lang}
            typing={inFlight > 0}
            slow={slow && inFlight > 0}
            onRetry={(item) => void send(item.text, item.id)}
          />
          <Composer lang={lang} pendingTexts={pendingTexts} onSend={(text) => void send(text)} />
        </div>
      )}
      {/* Stays mounted while the chat tab is shown, so an open call keeps running. */}
      <div className={cn('flex min-h-0 flex-1 flex-col', tab !== 'call' && 'hidden')}>
        <VoicePanel
          lang={lang}
          items={items}
          humanOwned={data.owner === 'human'}
          onSend={(text) => void send(text, undefined, 'voice')}
          onSwitchToChat={() => setTab('chat')}
        />
      </div>
    </div>
  )
}
