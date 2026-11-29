import { useCallback, useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { sendCallRtc, sendTicketMessage, staffVoiceToken } from '@/client/sdk.gen'
import { ticketKeys } from '@/features/board/queries'
import { int16ToBase64 } from '@/features/guest/voice/pcm'
import { errorMessage } from '@/lib/api'
import { t } from '@/lib/i18n'
import { ICE_SERVERS, RTC_ANSWER_TIMEOUT_MS, type RtcEvent, subscribeRtc } from '@/lib/rtc'

const LANG = 'en'
const ASR_URL = 'wss://api.gradium.ai/api/speech/asr'
/** Capture and ASR run at 24 kHz, the rate the Gradium ASR model expects. */
const SAMPLE_RATE = 24000
/** VAD inactivity probability above which the specialist's turn is finished. */
const END_OF_TURN_INACTIVITY = 0.5
/** Specialists speak English in the staff UI; the guest's language does not apply to their mic. */
const ASR_LANGUAGE = 'en'

export type StaffAudioPhase = 'off' | 'connecting' | 'live' | 'unavailable' | 'lost'

type Args = { ticketId: string; callId: string; enabled: boolean }

/**
 * The claimer's voice path for a human-handled call: WebRTC audio to the guest (signalled through the
 * server relay) plus live transcription of the specialist's mic, posted as `channel: "voice"` lines.
 * Teardown is idempotent and runs on hang-up, remote `bye`, `enabled` turning false, and unmount.
 */
export function useStaffAudio({ ticketId, callId, enabled }: Args) {
  const qc = useQueryClient()
  const [phase, setPhase] = useState<StaffAudioPhase>('off')
  const [muted, setMuted] = useState(false)

  const startingRef = useRef(false)
  // Bumped by every teardown so in-flight async steps from an old session become no-ops.
  const genRef = useRef(0)
  const mutedRef = useRef(false)
  const pcRef = useRef<RTCPeerConnection | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const ctxRef = useRef<AudioContext | null>(null)
  const nodesRef = useRef<AudioNode[]>([])
  const asrRef = useRef<WebSocket | null>(null)
  const asrReadyRef = useRef(false)
  const transcriptRef = useRef('')
  const flushingRef = useRef(false)
  const flushIdRef = useRef(0) // Gradium requires an integer flush_id
  const answerTimerRef = useRef<number | undefined>(undefined)
  const offerSentRef = useRef(false)
  const pendingIceRef = useRef<RTCIceCandidateInit[]>([])
  const remoteSetRef = useRef(false)
  const inboundIceRef = useRef<RTCIceCandidateInit[]>([])

  const release = useCallback(() => {
    genRef.current += 1
    startingRef.current = false
    window.clearTimeout(answerTimerRef.current)
    answerTimerRef.current = undefined
    const pc = pcRef.current
    pcRef.current = null
    if (pc) {
      pc.onicecandidate = null
      pc.ontrack = null
      pc.onconnectionstatechange = null
      pc.close()
    }
    const asr = asrRef.current
    asrRef.current = null
    if (asr) {
      asr.onopen = null
      asr.onmessage = null
      asr.onerror = null
      asr.onclose = null
      asr.close()
    }
    for (const node of nodesRef.current) node.disconnect()
    nodesRef.current = []
    streamRef.current?.getTracks().forEach((track) => track.stop())
    streamRef.current = null
    void ctxRef.current?.close()
    ctxRef.current = null
    const audio = audioRef.current
    audioRef.current = null
    if (audio) {
      audio.pause()
      audio.srcObject = null
    }
    asrReadyRef.current = false
    transcriptRef.current = ''
    flushingRef.current = false
    offerSentRef.current = false
    pendingIceRef.current = []
    remoteSetRef.current = false
    inboundIceRef.current = []
    mutedRef.current = false
  }, [])

  const teardown = useCallback(
    (next: StaffAudioPhase) => {
      release()
      setMuted(false)
      setPhase(next)
    },
    [release],
  )

  const postIce = useCallback(
    (candidate: RTCIceCandidateInit) => {
      // A dropped trickle candidate only slows setup; a real failure surfaces through connectionState.
      void sendCallRtc({
        path: { call_id: callId },
        body: { kind: 'ice', payload: { ...candidate } },
        throwOnError: true,
      }).catch(() => undefined)
    },
    [callId],
  )

  const sendBye = useCallback(() => {
    // Best effort: the call is ending regardless, and the guest also tears down on call end.
    void sendCallRtc({ path: { call_id: callId }, body: { kind: 'bye', payload: {} }, throwOnError: true }).catch(
      () => undefined,
    )
  }, [callId])

  const dropAsr = useCallback((ws: WebSocket) => {
    if (asrRef.current !== ws) return
    asrRef.current = null
    ws.onopen = null
    ws.onmessage = null
    ws.onerror = null
    ws.onclose = null
    ws.close()
    toast.error(t(LANG, 'staffCall.audio.transcribeOff'))
  }, [])

  const finishTurn = useCallback(() => {
    flushingRef.current = false
    const text = transcriptRef.current.trim()
    transcriptRef.current = ''
    if (!text) return
    sendTicketMessage({ path: { ticket_id: ticketId }, body: { text, channel: 'voice' }, throwOnError: true })
      .then(() => qc.invalidateQueries({ queryKey: ticketKeys.conversation(ticketId) }))
      .catch((error: unknown) => toast.error(errorMessage(error, t(LANG, 'error.generic'))))
  }, [qc, ticketId])

  const handleAsr = useCallback(
    (ws: WebSocket, raw: string) => {
      const msg = JSON.parse(raw) as { type: string; text?: string; vad?: { inactivity_prob?: number }[] }
      if (msg.type === 'ready') {
        asrReadyRef.current = true
      } else if (msg.type === 'text' && msg.text) {
        const current = transcriptRef.current
        transcriptRef.current = current ? `${current} ${msg.text.trim()}` : msg.text.trim()
      } else if (msg.type === 'step') {
        const inactivity = msg.vad?.[2]?.inactivity_prob
        if (
          typeof inactivity === 'number' &&
          inactivity > END_OF_TURN_INACTIVITY &&
          transcriptRef.current.trim() &&
          !flushingRef.current
        ) {
          flushingRef.current = true
          flushIdRef.current += 1
          ws.send(JSON.stringify({ type: 'flush', flush_id: flushIdRef.current }))
        }
      } else if (msg.type === 'flushed') {
        finishTurn()
      } else if (msg.type === 'error') {
        dropAsr(ws)
      }
    },
    [dropAsr, finishTurn],
  )

  /** Starts live transcription of the mic. Runs once the guest's audio is connected; the call stays up if this fails. */
  const startAsr = useCallback(
    async (gen: number) => {
      if (asrRef.current || ctxRef.current) return
      let token: string
      try {
        token = (await staffVoiceToken({ body: { call_id: callId }, throwOnError: true })).data.token
      } catch {
        if (gen === genRef.current) toast.error(t(LANG, 'staffCall.audio.transcribeOff'))
        return
      }
      if (gen !== genRef.current) return
      const stream = streamRef.current
      if (!stream) return

      const ctx = new AudioContext({ sampleRate: SAMPLE_RATE })
      ctxRef.current = ctx
      try {
        await ctx.audioWorklet.addModule('/pcm-capture-worklet.js')
      } catch {
        if (ctxRef.current === ctx) ctxRef.current = null
        void ctx.close()
        if (gen === genRef.current) toast.error(t(LANG, 'staffCall.audio.transcribeOff'))
        return
      }
      if (gen !== genRef.current) return

      const source = ctx.createMediaStreamSource(stream)
      const capture = new AudioWorkletNode(ctx, 'pcm-capture')
      // The capture graph must reach the destination to run, but it stays silent.
      const silence = ctx.createGain()
      silence.gain.value = 0
      source.connect(capture)
      capture.connect(silence)
      silence.connect(ctx.destination)
      nodesRef.current = [source, capture, silence]

      const ws = new WebSocket(`${ASR_URL}?token=${encodeURIComponent(token)}`)
      asrRef.current = ws
      asrReadyRef.current = false
      // A muted track still delivers silent frames, so the socket stays alive while muted.
      capture.port.onmessage = (event: MessageEvent<ArrayBuffer>) => {
        if (asrRef.current !== ws || !asrReadyRef.current || ws.readyState !== WebSocket.OPEN) return
        ws.send(JSON.stringify({ type: 'audio', audio: int16ToBase64(event.data) }))
      }
      ws.onopen = () =>
        ws.send(
          JSON.stringify({
            type: 'setup',
            model_name: 'default',
            input_format: 'pcm',
            json_config: { language: ASR_LANGUAGE },
          }),
        )
      ws.onmessage = (event) => handleAsr(ws, event.data as string)
      ws.onerror = () => dropAsr(ws)
      ws.onclose = () => dropAsr(ws)
    },
    [callId, dropAsr, handleAsr],
  )

  const start = useCallback(async () => {
    if (startingRef.current) return
    startingRef.current = true
    const gen = genRef.current
    setMuted(false)
    setPhase('connecting')

    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true },
      })
    } catch {
      if (gen === genRef.current) {
        startingRef.current = false
        setPhase('unavailable')
        toast.error(t(LANG, 'staffCall.audio.micDenied'))
      }
      return
    }
    if (gen !== genRef.current) {
      stream.getTracks().forEach((track) => track.stop())
      return
    }
    streamRef.current = stream
    stream.getAudioTracks().forEach((track) => {
      track.enabled = !mutedRef.current
    })

    const pc = new RTCPeerConnection({ iceServers: ICE_SERVERS })
    pcRef.current = pc
    for (const track of stream.getAudioTracks()) pc.addTrack(track, stream)
    pc.onicecandidate = (event) => {
      if (!event.candidate) return
      const candidate = event.candidate.toJSON()
      // The server must know the offer before its candidates, so hold them until the offer POST resolves.
      if (offerSentRef.current) postIce(candidate)
      else pendingIceRef.current.push(candidate)
    }
    pc.ontrack = (event) => {
      const audio = new Audio()
      audio.autoplay = true
      audio.srcObject = event.streams[0] ?? new MediaStream([event.track])
      audioRef.current = audio
    }
    pc.onconnectionstatechange = () => {
      if (gen !== genRef.current) return
      if (pc.connectionState === 'connected') {
        setPhase('live')
        void startAsr(gen)
      } else if (pc.connectionState === 'failed') {
        teardown('lost')
      }
    }

    try {
      const offer = await pc.createOffer()
      await pc.setLocalDescription(offer)
      const local = pc.localDescription
      if (!local) throw new Error('No local description')
      await sendCallRtc({
        path: { call_id: callId },
        body: { kind: 'offer', payload: { type: local.type, sdp: local.sdp } },
        throwOnError: true,
      })
    } catch (error) {
      if (gen === genRef.current) {
        teardown('unavailable')
        toast.error(errorMessage(error, t(LANG, 'error.generic')))
      }
      return
    }
    if (gen !== genRef.current) return

    offerSentRef.current = true
    for (const candidate of pendingIceRef.current.splice(0)) postIce(candidate)

    answerTimerRef.current = window.setTimeout(() => {
      answerTimerRef.current = undefined
      if (gen !== genRef.current || remoteSetRef.current) return
      sendBye()
      teardown('unavailable')
      toast(t(LANG, 'staffCall.audio.noAnswer'))
    }, RTC_ANSWER_TIMEOUT_MS)
  }, [callId, postIce, sendBye, startAsr, teardown])

  const onRtc = useCallback(
    (event: RtcEvent) => {
      if (event.from !== 'guest' || event.call_id !== callId) return
      const pc = pcRef.current
      if (!pc) return
      const gen = genRef.current
      if (event.kind === 'bye') {
        teardown('off')
      } else if (event.kind === 'answer') {
        const sdp = event.payload.sdp
        if (typeof sdp !== 'string' || remoteSetRef.current) return
        const description: RTCSessionDescriptionInit = { type: 'answer', sdp }
        pc.setRemoteDescription(description).then(
          () => {
            if (gen !== genRef.current) return
            remoteSetRef.current = true
            window.clearTimeout(answerTimerRef.current)
            answerTimerRef.current = undefined
            for (const candidate of inboundIceRef.current.splice(0)) {
              void pc.addIceCandidate(candidate).catch(() => undefined)
            }
          },
          (error: unknown) => {
            if (gen !== genRef.current) return
            teardown('unavailable')
            toast.error(errorMessage(error, t(LANG, 'error.generic')))
          },
        )
      } else if (event.kind === 'ice') {
        // Guest candidates can arrive before its answer is applied; buffer until the remote description is set.
        const { candidate: text, sdpMid, sdpMLineIndex } = event.payload
        if (typeof text !== 'string') return
        const candidate: RTCIceCandidateInit = {
          candidate: text,
          sdpMid: typeof sdpMid === 'string' ? sdpMid : null,
          sdpMLineIndex: typeof sdpMLineIndex === 'number' ? sdpMLineIndex : null,
        }
        if (remoteSetRef.current) void pc.addIceCandidate(candidate).catch(() => undefined)
        else inboundIceRef.current.push(candidate)
      }
    },
    [callId, teardown],
  )

  useEffect(() => subscribeRtc(onRtc), [onRtc])

  // Call ended or no longer mine: nothing may keep the mic or the socket open.
  useEffect(() => {
    if (!enabled) release()
  }, [enabled, release])

  // Leaving the ticket or switching calls ends the audio.
  useEffect(() => () => teardown('off'), [callId, teardown])

  const toggleMute = useCallback(() => {
    const next = !mutedRef.current
    mutedRef.current = next
    setMuted(next)
    streamRef.current?.getAudioTracks().forEach((track) => {
      track.enabled = !next
    })
  }, [])

  const hangUp = useCallback(() => {
    if (pcRef.current) sendBye()
    teardown('off')
  }, [sendBye, teardown])

  return { phase: enabled ? phase : 'off', muted: enabled && muted, start, toggleMute, hangUp }
}
