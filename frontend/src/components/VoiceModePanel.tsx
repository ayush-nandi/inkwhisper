import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Participant,
  Room,
  RoomEvent,
  Track,
  type RemoteTrack,
  type TranscriptionSegment,
} from 'livekit-client'
import { requestVoiceSessionToken } from '../services/voice'
import { IconAlert, IconMic, IconMicOff, IconX } from './Icons'
import './VoiceModePanel.css'

type VoiceConnectionState =
  | 'idle'
  | 'connecting'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'reconnecting'
  | 'disconnected'
  | 'error'

interface TranscriptEntry {
  id: string
  speaker: 'you' | 'companion'
  text: string
  isFinal: boolean
}

interface VoiceModePanelProps {
  bookId: string
  isReadyToRead: boolean
  responseLanguageLabel?: string
  onSaveProgressBeforeVoice: () => Promise<void>
  onTurnCompleted: () => void
  onClose: () => void
}

function mapAgentState(raw: string | undefined): VoiceConnectionState | null {
  switch ((raw || '').toLowerCase()) {
    case 'listening':
      return 'listening'
    case 'thinking':
      return 'thinking'
    case 'speaking':
      return 'speaking'
    case 'initializing':
      return 'connecting'
    default:
      return null
  }
}

function describeState(state: VoiceConnectionState): string {
  switch (state) {
    case 'connecting':
      return 'Connecting…'
    case 'listening':
      return 'Listening — speak naturally'
    case 'thinking':
      return 'Consulting your book…'
    case 'speaking':
      return 'Speaking (speak anytime to interrupt)'
    case 'reconnecting':
      return 'Reconnecting…'
    case 'disconnected':
      return 'Session ended'
    case 'error':
      return 'Voice unavailable'
    default:
      return 'Hands-free voice conversation'
  }
}

function formatMicError(error: unknown): string {
  if (error instanceof DOMException) {
    if (error.name === 'NotAllowedError' || error.name === 'PermissionDeniedError') {
      return 'Microphone permission was denied. Allow microphone access in your browser and try again.'
    }
    if (error.name === 'NotFoundError' || error.name === 'DevicesNotFoundError') {
      return 'No microphone was found on this device.'
    }
  }
  if (error instanceof Error && error.message.trim()) {
    return error.message
  }
  return 'Could not start Live Voice session.'
}

export function VoiceModePanel({
  bookId,
  isReadyToRead,
  responseLanguageLabel,
  onSaveProgressBeforeVoice,
  onTurnCompleted,
  onClose,
}: VoiceModePanelProps) {
  const [state, setState] = useState<VoiceConnectionState>('idle')
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [micMuted, setMicMuted] = useState(false)
  const [needsAudioResume, setNeedsAudioResume] = useState(false)
  const [transcripts, setTranscripts] = useState<TranscriptEntry[]>([])
  const [maxDurationSec, setMaxDurationSec] = useState<number | null>(null)

  const roomRef = useRef<Room | null>(null)
  const audioContainerRef = useRef<HTMLDivElement | null>(null)
  const connectingRef = useRef(false)
  const mountedRef = useRef(true)
  const sessionAbortRef = useRef<AbortController | null>(null)

  const detachAllAudio = useCallback(() => {
    const container = audioContainerRef.current
    if (!container) {
      return
    }
    while (container.firstChild) {
      const node = container.firstChild as HTMLMediaElement
      if (typeof node.pause === 'function') {
        node.pause()
      }
      container.removeChild(node)
    }
  }, [])

  const disconnectRoom = useCallback(
    async (nextState: VoiceConnectionState = 'disconnected') => {
      sessionAbortRef.current?.abort()
      sessionAbortRef.current = null
      connectingRef.current = false
      const room = roomRef.current
      roomRef.current = null
      if (room) {
        try {
          await room.disconnect()
        } catch {
          // Ignore disconnect errors during cleanup.
        }
      }
      detachAllAudio()
      if (mountedRef.current) {
        setMicMuted(false)
        setNeedsAudioResume(false)
        setState(nextState)
      }
      onTurnCompleted()
    },
    [detachAllAudio, onTurnCompleted],
  )

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      sessionAbortRef.current?.abort()
      const room = roomRef.current
      roomRef.current = null
      if (room) {
        void room.disconnect()
      }
      detachAllAudio()
    }
  }, [detachAllAudio])

  const upsertTranscript = useCallback(
    (speaker: 'you' | 'companion', segment: TranscriptionSegment) => {
      const text = (segment.text || '').trim()
      if (!text) {
        return
      }
      setTranscripts((prev) => {
        const idx = prev.findIndex((item) => item.id === segment.id)
        const nextEntry: TranscriptEntry = {
          id: segment.id,
          speaker,
          text,
          isFinal: Boolean(segment.final),
        }
        if (idx === -1) {
          return [...prev.slice(-7), nextEntry]
        }
        const copy = [...prev]
        copy[idx] = nextEntry
        return copy
      })
      if (speaker === 'companion' && segment.final) {
        onTurnCompleted()
      }
    },
    [onTurnCompleted],
  )

  const handleStart = async () => {
    if (connectingRef.current || roomRef.current || !isReadyToRead) {
      return
    }
    connectingRef.current = true
    setErrorMessage(null)
    setTranscripts([])
    setNeedsAudioResume(false)
    setMicMuted(false)
    setState('connecting')

    const controller = new AbortController()
    sessionAbortRef.current = controller

    try {
      // Save reading progress first so spoiler boundary matches current page.
      await onSaveProgressBeforeVoice()
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }

      // Check microphone availability/permission early before minting a room.
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error('This browser does not support microphone audio.')
      }
      const probeStream = await navigator.mediaDevices.getUserMedia({ audio: true })
      probeStream.getTracks().forEach((track) => track.stop())
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }

      const tokenResp = await requestVoiceSessionToken(bookId, controller.signal)
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setMaxDurationSec(tokenResp.max_session_seconds)

      const room = new Room({
        adaptiveStream: true,
        dynacast: true,
      })
      roomRef.current = room

      room.on(RoomEvent.TrackSubscribed, (track: RemoteTrack) => {
        if (track.kind !== Track.Kind.Audio || !audioContainerRef.current) {
          return
        }
        const el = track.attach()
        el.setAttribute('autoplay', 'true')
        el.setAttribute('playsinline', 'true')
        audioContainerRef.current.appendChild(el)
      })

      room.on(RoomEvent.TrackUnsubscribed, (track: RemoteTrack) => {
        if (track.kind !== Track.Kind.Audio) {
          return
        }
        track.detach().forEach((el) => el.remove())
      })

      room.on(RoomEvent.AudioPlaybackStatusChanged, () => {
        if (mountedRef.current) {
          setNeedsAudioResume(!room.canPlaybackAudio)
        }
      })

      room.on(RoomEvent.ParticipantAttributesChanged, (changed, participant) => {
        if (participant.isLocal) {
          return
        }
        const agentState = mapAgentState(changed['lk.agent.state'] ?? participant.attributes['lk.agent.state'])
        if (agentState && mountedRef.current) {
          setState(agentState)
        }
      })

      room.on(RoomEvent.ActiveSpeakersChanged, (speakers: Participant[]) => {
        if (!mountedRef.current) {
          return
        }
        if (speakers.some((s) => !s.isLocal)) {
          setState('speaking')
        }
      })

      room.on(
        RoomEvent.TranscriptionReceived,
        (segments: TranscriptionSegment[], participant?: Participant) => {
          if (!mountedRef.current) {
            return
          }
          const speaker: 'you' | 'companion' = participant?.isLocal ? 'you' : 'companion'
          for (const seg of segments) {
            upsertTranscript(speaker, seg)
          }
        },
      )

      room.on(RoomEvent.Reconnecting, () => {
        if (mountedRef.current) {
          setState('reconnecting')
        }
      })

      room.on(RoomEvent.Reconnected, () => {
        if (mountedRef.current) {
          setState('listening')
        }
      })

      room.on(RoomEvent.Disconnected, () => {
        detachAllAudio()
        if (roomRef.current === room) {
          roomRef.current = null
        }
        connectingRef.current = false
        if (mountedRef.current) {
          setMicMuted(false)
          setNeedsAudioResume(false)
          setState('disconnected')
        }
        onTurnCompleted()
      })

      await room.connect(tokenResp.livekit_url, tokenResp.access_token)
      if (!mountedRef.current || controller.signal.aborted) {
        await room.disconnect()
        return
      }

      await room.startAudio().catch(() => {
        if (mountedRef.current) {
          setNeedsAudioResume(true)
        }
      })
      await room.localParticipant.setMicrophoneEnabled(true)

      if (mountedRef.current) {
        setState('listening')
      }
    } catch (error: unknown) {
      const room = roomRef.current
      roomRef.current = null
      if (room) {
        await room.disconnect().catch(() => undefined)
      }
      detachAllAudio()
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setErrorMessage(formatMicError(error))
      setState('error')
    } finally {
      connectingRef.current = false
      if (sessionAbortRef.current === controller) {
        sessionAbortRef.current = null
      }
    }
  }

  const handleToggleMute = async () => {
    const room = roomRef.current
    if (!room) {
      return
    }
    const nextMuted = !micMuted
    try {
      await room.localParticipant.setMicrophoneEnabled(!nextMuted)
      setMicMuted(nextMuted)
    } catch (error: unknown) {
      setErrorMessage(formatMicError(error))
    }
  }

  const handleResumeAudio = async () => {
    const room = roomRef.current
    if (!room) {
      return
    }
    try {
      await room.startAudio()
      setNeedsAudioResume(false)
    } catch {
      setNeedsAudioResume(true)
    }
  }

  const isActive =
    state === 'connecting' ||
    state === 'listening' ||
    state === 'thinking' ||
    state === 'speaking' ||
    state === 'reconnecting'

  const latestEntries = transcripts.slice(-3)

  return (
    <section className="voice-panel" aria-label="Live Voice Mode">
      <div className="voice-panel-head">
        <div className="voice-status-wrap">
          <span
            className={`voice-status-dot is-${state}`}
            aria-hidden="true"
          />
          <div className="voice-status-copy">
            <strong>Live Voice</strong>
            <span aria-live="polite">
              {describeState(state)}
              {responseLanguageLabel && state === 'idle'
                ? ` · ${responseLanguageLabel}`
                : ''}
            </span>
          </div>
        </div>
        <button
          type="button"
          className="toc-close"
          onClick={() => {
            void disconnectRoom('idle')
            onClose()
          }}
          aria-label="Close Live Voice"
        >
          <IconX size={15} />
        </button>
      </div>

      {errorMessage && (
        <div className="voice-error" role="alert">
          <IconAlert size={14} />
          <span>{errorMessage}</span>
        </div>
      )}

      {needsAudioResume && isActive && (
        <button
          type="button"
          className="reader-btn reader-btn-compact voice-resume-btn"
          onClick={() => void handleResumeAudio()}
        >
          Enable audio playback
        </button>
      )}

      {latestEntries.length > 0 && (
        <div className="voice-transcript" aria-live="polite">
          {latestEntries.map((entry) => (
            <p
              key={entry.id}
              className={`voice-line voice-line--${entry.speaker} ${entry.isFinal ? '' : 'is-partial'}`}
            >
              <span className="voice-line-role">
                {entry.speaker === 'you' ? 'You' : 'InkWhisper'}
              </span>{' '}
              {entry.text}
            </p>
          ))}
        </div>
      )}

      <div className="voice-controls">
        {!isActive ? (
          <button
            type="button"
            className="reader-btn reader-btn-primary voice-start-btn"
            onClick={() => void handleStart()}
            disabled={!isReadyToRead}
          >
            <IconMic size={15} />
            <span>
              {state === 'disconnected' || state === 'error'
                ? 'Start again'
                : 'Start Live Voice'}
            </span>
          </button>
        ) : (
          <>
            <button
              type="button"
              className={`reader-btn reader-btn-compact voice-mute-btn ${micMuted ? 'is-muted' : ''}`}
              onClick={() => void handleToggleMute()}
              disabled={state === 'connecting'}
              aria-pressed={micMuted}
            >
              {micMuted ? <IconMicOff size={14} /> : <IconMic size={14} />}
              <span>{micMuted ? 'Unmute' : 'Mute'}</span>
            </button>
            <button
              type="button"
              className="reader-btn reader-btn-compact voice-end-btn"
              onClick={() => void disconnectRoom('disconnected')}
            >
              End session
            </button>
          </>
        )}
      </div>

      <p className="voice-footnote">
        Audio is streamed live — raw recordings are not stored.
        {maxDurationSec ? ` Session limit: ${Math.round(maxDurationSec / 60)} min.` : ''}
      </p>

      <div ref={audioContainerRef} className="visually-hidden" aria-hidden="true" />
    </section>
  )
}
