import { useCallback, useEffect, useRef, useState } from 'react'
import { voiceToken } from '@/client/sdk.gen'
import type { Lang } from '@/lib/i18n'
import { base64ToFloat32, frameLevel, int16ToBase64 } from './pcm'

const ASR_URL = 'wss://api.gradium.ai/api/speech/asr'
const TTS_URL = 'wss://api.gradium.ai/api/speech/tts'
/** Capture and ASR run at 24 kHz; TTS arrives at its own rate and Web Audio resamples it for playback. */
const SAMPLE_RATE = 24000
/** The pause after speech must last this long before the turn is sent; shorter pauses are mid-sentence. */
const END_OF_TURN_HOLD_MS = 900
/** Peak mic level (see frameLevel) a turn must reach to count as speech; quieter "text" is noise. */
const MIN_SPEECH_LEVEL = 0.03
/** VAD inactivity probability above which the guest's turn is considered finished. */
const END_OF_TURN_INACTIVITY = 0.5
/** Mic stays muted this long after the last TTS buffer, plus the device's output latency, so speaker echo does not feed back. */
const TAIL_MS = 400
/** If no reply arrives after the guest stops talking, the panel goes back to listening. */
const THINKING_MS = 30000
const BARS = 24

export type VoicePhase = 'idle' | 'connecting' | 'listening' | 'thinking' | 'speaking'
export type VoiceFailure = 'token' | 'mic' | 'socket' | 'tts'

type Options = {
  lang: Lang
  onTurn: (text: string) => void
  onFailure: (reason: VoiceFailure) => void
}

type Session = { token: string; voice_id: string }

async function issueToken(): Promise<Session> {
  const { data } = await voiceToken({ throwOnError: true })
  return { token: data.token, voice_id: data.voice_id }
}

function joinTranscript(current: string, next: string): string {
  return current ? `${current} ${next.trim()}` : next.trim()
}

/** Owns one guest voice call: mic → Gradium ASR, guest turns out, agent/human text → Gradium TTS. */
export function useVoiceCall({ lang, onTurn, onFailure }: Options) {
  const [active, setActive] = useState(false)
  const [phase, setPhase] = useState<VoicePhase>('idle')
  const [transcript, setTranscript] = useState('')
  const [levels, setLevels] = useState<number[]>([])
  const [latencyMs, setLatencyMs] = useState<number | null>(null)
  const [muted, setMuted] = useState(false)
  // The mic of the running call (the same track the ASR reads), for the specialist's audio call.
  const [micStream, setMicStream] = useState<MediaStream | null>(null)

  const onTurnRef = useRef(onTurn)
  const onFailureRef = useRef(onFailure)
  const langRef = useRef(lang)
  useEffect(() => {
    onTurnRef.current = onTurn
    onFailureRef.current = onFailure
    langRef.current = lang
  })

  const activeRef = useRef(false)
  const ctxRef = useRef<AudioContext | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const nodesRef = useRef<AudioNode[]>([])
  const asrRef = useRef<WebSocket | null>(null)
  const asrReadyRef = useRef(false)
  const transcriptRef = useRef('')
  const flushingRef = useRef(false)
  const flushIdRef = useRef(0) // Gradium requires an integer flush_id
  const flushedAtRef = useRef<number | null>(null)
  const gateRef = useRef(false)
  const gateTimerRef = useRef<number | undefined>(undefined)
  const thinkTimerRef = useRef<number | undefined>(undefined)
  const ttsSocketsRef = useRef<Set<WebSocket>>(new Set())
  const playingRef = useRef<AudioBufferSourceNode[]>([])
  const nextStartRef = useRef(0)
  const pendingSpeechRef = useRef(0)
  const mutedRef = useRef(false)
  // Spoken once, when the ASR socket is ready; cleared when taken so a reconnect never repeats it.
  const greetingRef = useRef<string | null>(null)

  // A disabled track still delivers (silent) frames, so the ASR socket stays alive while muted.
  const toggleMute = useCallback(() => {
    const next = !mutedRef.current
    mutedRef.current = next
    setMuted(next)
    streamRef.current?.getAudioTracks().forEach((track) => {
      track.enabled = !next
    })
  }, [])

  const clearThinking = useCallback(() => {
    clearTimeout(thinkTimerRef.current)
    thinkTimerRef.current = undefined
  }, [])

  const endCall = useCallback(() => {
    activeRef.current = false
    const asr = asrRef.current
    asrRef.current = null
    if (asr) {
      asr.onclose = null
      asr.onerror = null
      asr.close()
    }
    for (const node of nodesRef.current) node.disconnect()
    nodesRef.current = []
    streamRef.current?.getTracks().forEach((track) => track.stop())
    streamRef.current = null
    setMicStream(null)
    for (const source of playingRef.current) {
      source.onended = null
      try {
        source.stop()
      } catch {
        // Already stopped.
      }
    }
    playingRef.current = []
    for (const ws of ttsSocketsRef.current) ws.close()
    ttsSocketsRef.current.clear()
    void ctxRef.current?.close()
    ctxRef.current = null
    clearTimeout(gateTimerRef.current)
    gateTimerRef.current = undefined
    clearThinking()
    asrReadyRef.current = false
    greetingRef.current = null
    transcriptRef.current = ''
    flushingRef.current = false
    flushedAtRef.current = null
    gateRef.current = false
    pendingSpeechRef.current = 0
    nextStartRef.current = 0
    setActive(false)
    setPhase('idle')
    setTranscript('')
    setLevels([])
    mutedRef.current = false
    setMuted(false)
  }, [clearThinking])

  const abort = useCallback(
    (reason: VoiceFailure) => {
      if (!activeRef.current) return
      endCall()
      onFailureRef.current(reason)
    },
    [endCall],
  )

  // Leaving the guest page ends any call in progress.
  useEffect(() => () => endCall(), [endCall])

  const settle = useCallback(() => {
    if (!activeRef.current) return
    if (pendingSpeechRef.current > 0 || playingRef.current.length > 0) return
    clearTimeout(gateTimerRef.current)
    gateTimerRef.current = setTimeout(() => {
      gateTimerRef.current = undefined
      if (pendingSpeechRef.current === 0 && playingRef.current.length === 0) gateRef.current = false
    }, TAIL_MS + (ctxRef.current?.outputLatency ?? 0) * 1000)
    setPhase((prev) => (prev === 'speaking' ? 'listening' : prev))
  }, [])

  const playSamples = useCallback(
    (samples: Float32Array<ArrayBuffer>, rate: number) => {
      const ctx = ctxRef.current
      if (!ctx) return
      const buffer = ctx.createBuffer(1, samples.length, rate)
      buffer.copyToChannel(samples, 0)
      const source = ctx.createBufferSource()
      source.buffer = buffer
      source.connect(ctx.destination)
      const startAt = Math.max(ctx.currentTime + 0.02, nextStartRef.current)
      source.start(startAt)
      nextStartRef.current = startAt + buffer.duration
      playingRef.current.push(source)
      if (flushedAtRef.current !== null) {
        setLatencyMs(Math.round(performance.now() - flushedAtRef.current))
        flushedAtRef.current = null
      }
      source.onended = () => {
        playingRef.current = playingRef.current.filter((s) => s !== source)
        settle()
      }
    },
    [settle],
  )

  /** Streams one utterance through Gradium TTS; resolves once the server has sent all audio. */
  const streamTts = useCallback(
    (text: string, session: Session) =>
      new Promise<void>((resolve, reject) => {
        const ws = new WebSocket(`${TTS_URL}?token=${encodeURIComponent(session.token)}`)
        ttsSocketsRef.current.add(ws)
        let rate = 48000
        let finished = false
        const finish = (error?: Error) => {
          if (finished) return
          finished = true
          ttsSocketsRef.current.delete(ws)
          ws.close()
          if (error) reject(error)
          else resolve()
        }
        ws.onopen = () => ws.send(JSON.stringify({ type: 'setup', voice_id: session.voice_id, output_format: 'pcm' }))
        ws.onmessage = (event) => {
          const msg = JSON.parse(event.data as string) as { type: string; sample_rate?: number; audio?: string }
          if (msg.type === 'ready') {
            rate = msg.sample_rate ?? rate
            ws.send(JSON.stringify({ type: 'text', text }))
            ws.send(JSON.stringify({ type: 'end_of_stream' }))
          } else if (msg.type === 'audio' && msg.audio) {
            playSamples(base64ToFloat32(msg.audio), rate)
          } else if (msg.type === 'end_of_stream') {
            finish()
          } else if (msg.type === 'error') {
            finish(new Error('tts error'))
          }
        }
        ws.onerror = () => finish(new Error('tts socket'))
        ws.onclose = () => finish()
      }),
    [playSamples],
  )

  /** Speaks one agent or team-member message. Mic is muted for the duration (half-duplex). */
  const speak = useCallback(
    async (text: string) => {
      if (!activeRef.current) return
      const plain = text.replace(/https?:\/\/\S+/g, '').trim()
      if (!plain) return
      clearTimeout(gateTimerRef.current)
      gateTimerRef.current = undefined
      clearThinking()
      pendingSpeechRef.current += 1
      gateRef.current = true
      setPhase('speaking')
      try {
        const session = await issueToken()
        await streamTts(plain, session)
      } catch {
        pendingSpeechRef.current -= 1
        abort('tts')
        return
      }
      pendingSpeechRef.current -= 1
      settle()
    },
    [abort, clearThinking, settle, streamTts],
  )

  const quietSinceRef = useRef<number | null>(null)
  const peakLevelRef = useRef(0)

  const finishTurn = useCallback(() => {
    flushingRef.current = false
    const text = transcriptRef.current.trim()
    const peak = peakLevelRef.current
    transcriptRef.current = ''
    peakLevelRef.current = 0
    setTranscript('')
    // Noise and recognizer hallucinations on near-silence are not turns: no letters, or the mic
    // never rose above room level while this was "heard".
    if (!text || !/\p{L}/u.test(text) || peak < MIN_SPEECH_LEVEL) return
    flushedAtRef.current = performance.now()
    setPhase('thinking')
    clearThinking()
    thinkTimerRef.current = setTimeout(() => {
      thinkTimerRef.current = undefined
      setPhase((prev) => (prev === 'thinking' ? 'listening' : prev))
    }, THINKING_MS)
    onTurnRef.current(text)
  }, [clearThinking])

  const handleAsr = useCallback(
    (ws: WebSocket, raw: string) => {
      const msg = JSON.parse(raw) as {
        type: string
        text?: string
        vad?: { inactivity_prob?: number }[]
      }
      if (msg.type === 'ready') {
        asrReadyRef.current = true
        const greeting = greetingRef.current
        greetingRef.current = null
        if (greeting) void speak(greeting)
      } else if (msg.type === 'text' && msg.text) {
        transcriptRef.current = joinTranscript(transcriptRef.current, msg.text)
        setTranscript(transcriptRef.current)
        quietSinceRef.current = null // more words: the pause was mid-sentence
      } else if (msg.type === 'step') {
        const inactivity = msg.vad?.[2]?.inactivity_prob
        if (typeof inactivity !== 'number' || inactivity <= END_OF_TURN_INACTIVITY) {
          quietSinceRef.current = null
        } else if (transcriptRef.current.trim() && !flushingRef.current) {
          // The turn ends only after the pause has held, so a breath between phrases isn't a turn.
          const now = performance.now()
          quietSinceRef.current ??= now
          if (now - quietSinceRef.current >= END_OF_TURN_HOLD_MS) {
            quietSinceRef.current = null
            flushingRef.current = true
            flushIdRef.current += 1
            ws.send(JSON.stringify({ type: 'flush', flush_id: flushIdRef.current }))
          }
        }
      } else if (msg.type === 'flushed') {
        finishTurn()
      } else if (msg.type === 'error') {
        abort('socket')
      }
    },
    [abort, finishTurn, speak],
  )

  const start = useCallback(async (greeting?: string) => {
    if (activeRef.current) return
    greetingRef.current = greeting ?? null
    activeRef.current = true
    setActive(true)
    setPhase('connecting')
    setTranscript('')
    setLatencyMs(null)

    let token: string
    try {
      token = (await issueToken()).token
    } catch {
      abort('token')
      return
    }
    if (!activeRef.current) return

    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      })
    } catch {
      abort('mic')
      return
    }
    if (!activeRef.current) {
      stream.getTracks().forEach((track) => track.stop())
      return
    }
    streamRef.current = stream
    setMicStream(stream)
    stream.getAudioTracks().forEach((track) => {
      track.enabled = !mutedRef.current
    })

    const ctx = new AudioContext({ sampleRate: SAMPLE_RATE })
    ctxRef.current = ctx
    try {
      await ctx.audioWorklet.addModule('/pcm-capture-worklet.js')
    } catch {
      abort('mic')
      return
    }
    if (!activeRef.current) return

    const source = ctx.createMediaStreamSource(stream)
    const capture = new AudioWorkletNode(ctx, 'pcm-capture')
    // The capture graph must reach the destination to run, but it stays silent.
    const silence = ctx.createGain()
    silence.gain.value = 0
    source.connect(capture)
    capture.connect(silence)
    silence.connect(ctx.destination)
    nodesRef.current = [source, capture, silence]

    capture.port.onmessage = (event: MessageEvent<ArrayBuffer>) => {
      const level = frameLevel(event.data)
      setLevels((prev) => [...prev.slice(-(BARS - 1)), level])
      const ws = asrRef.current
      if (!ws || ws.readyState !== WebSocket.OPEN || !asrReadyRef.current || gateRef.current) return
      peakLevelRef.current = Math.max(peakLevelRef.current, level)
      ws.send(JSON.stringify({ type: 'audio', audio: int16ToBase64(event.data) }))
    }

    const ws = new WebSocket(`${ASR_URL}?token=${encodeURIComponent(token)}`)
    asrRef.current = ws
    asrReadyRef.current = false
    ws.onopen = () =>
      ws.send(
        JSON.stringify({
          type: 'setup',
          model_name: 'default',
          input_format: 'pcm',
          json_config: { language: langRef.current },
        }),
      )
    ws.onmessage = (event) => handleAsr(ws, event.data as string)
    ws.onerror = () => abort('socket')
    ws.onclose = () => abort('socket')
    setPhase('listening')
  }, [abort, handleAsr])

  return { active, phase, transcript, levels, latencyMs, muted, micStream, toggleMute, start, endCall, speak }
}
