import { useCallback, useEffect, useRef, useState } from 'react'
import { sendGuestCallRtc } from '@/client/sdk.gen'
import { ICE_SERVERS } from '@/lib/rtc'

/** An `rtc` push from the conversation socket. Only the specialist's signals arrive here. */
export type RtcPush = {
  call_id: string
  from: string
  kind: 'offer' | 'answer' | 'ice' | 'bye'
  payload?: Record<string, unknown>
}

/** One answered connection. Replaced whenever the specialist sends a new offer. */
type Session = {
  callId: string
  pc: RTCPeerConnection
  remoteSet: boolean
  /** Remote ICE that arrived before the offer was applied. */
  pendingRemote: RTCIceCandidateInit[]
  answered: boolean
  /** Local ICE gathered before the answer reached the server; sent after it, in order. */
  pendingLocal: RTCIceCandidateInit[]
}

type Options = {
  /** The mic of the active voice call; null when no voice call is running. */
  micStream: MediaStream | null
}

/**
 * Guest side of the specialist's audio call. Answers the specialist's offer with the guest's mic
 * and plays the specialist's voice. Offers are ignored while no voice call is active.
 * Browser echo cancellation keeps the remote voice out of the guest's ASR; this hook never touches
 * the ASR gate.
 */
export function useGuestAudio({ micStream }: Options) {
  const [connected, setConnected] = useState(false)
  const sessionRef = useRef<Session | null>(null)
  const micRef = useRef<MediaStream | null>(micStream)
  const audioRef = useRef<HTMLAudioElement | null>(null)

  /** Closes the connection. `notify` tells the specialist with a best-effort `bye`. */
  const teardown = useCallback((notify: boolean) => {
    const session = sessionRef.current
    if (!session) return
    sessionRef.current = null
    session.pc.close()
    if (audioRef.current) audioRef.current.srcObject = null
    setConnected(false)
    if (notify) {
      void sendGuestCallRtc({
        path: { call_id: session.callId },
        body: { kind: 'bye', payload: {} },
        throwOnError: true,
      }).catch(() => undefined)
    }
  }, [])

  // The mic leaves with the voice call, so the audio call leaves with it.
  useEffect(() => {
    micRef.current = micStream
    if (micStream === null) teardown(true)
  }, [micStream, teardown])

  // Leaving the guest page ends the audio call too.
  useEffect(
    () => () => {
      teardown(true)
      audioRef.current?.pause()
      audioRef.current = null
    },
    [teardown],
  )

  const postIce = useCallback((session: Session, candidate: RTCIceCandidateInit) => {
    void sendGuestCallRtc({
      path: { call_id: session.callId },
      body: { kind: 'ice', payload: { ...candidate } },
      throwOnError: true,
    }).catch(() => undefined)
  }, [])

  const acceptOffer = useCallback(
    async (callId: string, offer: RTCSessionDescriptionInit) => {
      const mic = micRef.current
      if (!mic) return
      teardown(false)

      const pc = new RTCPeerConnection({ iceServers: ICE_SERVERS })
      const session: Session = { callId, pc, remoteSet: false, pendingRemote: [], answered: false, pendingLocal: [] }
      sessionRef.current = session
      mic.getAudioTracks().forEach((track) => pc.addTrack(track, mic))

      pc.ontrack = (event) => {
        if (sessionRef.current !== session) return
        let audio = audioRef.current
        if (!audio) {
          audio = new Audio()
          audio.autoplay = true
          audio.setAttribute('playsinline', '')
          audioRef.current = audio
        }
        audio.srcObject = event.streams[0] ?? new MediaStream([event.track])
        void audio.play().catch(() => undefined)
      }
      pc.onicecandidate = (event) => {
        if (!event.candidate || sessionRef.current !== session) return
        const candidate = event.candidate.toJSON()
        if (session.answered) postIce(session, candidate)
        else session.pendingLocal.push(candidate)
      }
      pc.onconnectionstatechange = () => {
        if (sessionRef.current !== session) return
        setConnected(pc.connectionState === 'connected')
        if (pc.connectionState === 'failed') teardown(false)
      }

      try {
        await pc.setRemoteDescription(offer)
        if (sessionRef.current !== session) return
        session.remoteSet = true
        for (const candidate of session.pendingRemote.splice(0)) await pc.addIceCandidate(candidate).catch(() => undefined)

        const answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        if (sessionRef.current !== session) return
        const local = pc.localDescription
        if (!local) return
        await sendGuestCallRtc({
          path: { call_id: callId },
          body: { kind: 'answer', payload: { type: local.type, sdp: local.sdp } },
          throwOnError: true,
        })
        if (sessionRef.current !== session) return
        session.answered = true
        for (const candidate of session.pendingLocal.splice(0)) postIce(session, candidate)
      } catch {
        // The specialist times out and falls back to typing; the voice call keeps running.
        if (sessionRef.current === session) teardown(false)
      }
    },
    [postIce, teardown],
  )

  /** Applies one `rtc` push. Pushes from anyone but the specialist are ignored. */
  const handleSignal = useCallback(
    (push: RtcPush) => {
      if (push.from !== 'staff') return
      const payload = push.payload ?? {}
      if (push.kind === 'offer') {
        if (payload.type !== 'offer' || typeof payload.sdp !== 'string') return
        void acceptOffer(push.call_id, { type: 'offer', sdp: payload.sdp })
        return
      }
      const session = sessionRef.current
      if (!session || session.callId !== push.call_id) return
      if (push.kind === 'ice') {
        if (typeof payload.candidate !== 'string' || !payload.candidate) return
        const candidate = payload as RTCIceCandidateInit
        if (session.remoteSet) void session.pc.addIceCandidate(candidate).catch(() => undefined)
        else session.pendingRemote.push(candidate)
      } else if (push.kind === 'bye') {
        teardown(false)
      }
    },
    [acceptOffer, teardown],
  )

  const hangUp = useCallback(() => teardown(false), [teardown])

  return { connected, handleSignal, hangUp }
}
