/** Public STUN only: browser-to-browser audio works on most networks; add a TURN entry here if it fails on strict NATs. */
export const ICE_SERVERS: RTCIceServer[] = [
  { urls: 'stun:stun.l.google.com:19302' },
  { urls: 'stun:stun.cloudflare.com:3478' },
]

/** How long the specialist waits for the guest's answer before falling back to typing. */
export const RTC_ANSWER_TIMEOUT_MS = 10_000

/** A signal the server relays for a call. Guest signals arrive on the claimer's user topic; StaffShell publishes them here. */
export type RtcEvent = {
  type: 'rtc'
  call_id: string
  from: 'staff' | 'guest'
  kind: 'offer' | 'answer' | 'ice' | 'bye'
  payload: Record<string, unknown>
}

type RtcListener = (event: RtcEvent) => void
const listeners = new Set<RtcListener>()

/** Module-level bus: React state per ICE candidate could drop bursts, so the call hook subscribes here instead. */
export function subscribeRtc(listener: RtcListener): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function publishRtc(event: RtcEvent): void {
  for (const listener of listeners) listener(event)
}
