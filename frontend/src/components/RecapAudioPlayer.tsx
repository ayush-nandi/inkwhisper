import {
  type CSSProperties,
  type KeyboardEvent,
  type PointerEvent,
  type ReactEventHandler,
  useCallback,
  useEffect,
  useRef,
  useState,
} from 'react'
import { IconHeadphones, IconPause, IconPlay, IconRotateCcw } from './Icons'
import './RecapAudioPlayer.css'

// Consistent decorative bar contour (not derived from live audio amplitude).
const WAVE_BARS = [
  28, 42, 64, 48, 80, 56, 36, 72, 92, 62, 44, 78, 88, 52, 34, 68, 96, 66, 46,
  74, 58, 38, 82, 60, 40, 70, 50, 32, 54, 44, 30, 22,
]

function formatTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) {
    return '0:00'
  }
  const total = Math.floor(seconds)
  const mins = Math.floor(total / 60)
  const secs = total % 60
  return `${mins}:${secs.toString().padStart(2, '0')}`
}

interface RecapAudioPlayerProps {
  label?: string
  audioUrl: string | null
  isGenerating: boolean
  generatingText?: string
  errorMessage: string | null
  disabled?: boolean
  preload?: 'none' | 'metadata' | 'auto'
  autoPlayOnLoad?: boolean
  ariaLabel?: string
  staleNotice?: string | null
  onAudioElementChange?: (el: HTMLAudioElement | null) => void
  onRequestGenerate: () => void
  onLoadStart?: ReactEventHandler<HTMLAudioElement>
  onLoadedMetadata?: ReactEventHandler<HTMLAudioElement>
  onCanPlay?: ReactEventHandler<HTMLAudioElement>
  onWaiting?: ReactEventHandler<HTMLAudioElement>
  onStalled?: ReactEventHandler<HTMLAudioElement>
  onPlaying?: ReactEventHandler<HTMLAudioElement>
  onEnded?: ReactEventHandler<HTMLAudioElement>
  onError?: ReactEventHandler<HTMLAudioElement>
}

export function RecapAudioPlayer({
  label = 'Voice recap',
  audioUrl,
  isGenerating,
  generatingText = 'Preparing…',
  errorMessage,
  disabled = false,
  preload = 'metadata',
  autoPlayOnLoad = false,
  ariaLabel = 'Voice recap player',
  staleNotice = null,
  onAudioElementChange,
  onRequestGenerate,
  onLoadStart,
  onLoadedMetadata,
  onCanPlay,
  onWaiting,
  onStalled,
  onPlaying,
  onEnded,
  onError,
}: RecapAudioPlayerProps) {
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const waveformRef = useRef<HTMLDivElement | null>(null)
  const isSeekingRef = useRef(false)

  const [isPlaying, setIsPlaying] = useState(false)
  const [isEnded, setIsEnded] = useState(false)
  const [isBuffering, setIsBuffering] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)
  const [duration, setDuration] = useState(0)
  const [prevAudioUrl, setPrevAudioUrl] = useState(audioUrl)

  // Reset UI playback state cleanly whenever the active audio URL changes.
  if (prevAudioUrl !== audioUrl) {
    setPrevAudioUrl(audioUrl)
    setIsPlaying(false)
    setIsEnded(false)
    setIsBuffering(false)
    setCurrentTime(0)
    setDuration(0)
  }

  // Sync audio element reference with parent and stop playback cleanly on unmount/URL change.
  useEffect(() => {
    const audio = audioRef.current
    onAudioElementChange?.(audio)
    if (audio && autoPlayOnLoad && audioUrl) {
      audio.play().catch(() => {
        // Browser blocked autoplay; user can press Play manually.
      })
    }
    return () => {
      if (audio) {
        audio.pause()
      }
      onAudioElementChange?.(null)
    }
  }, [audioUrl, autoPlayOnLoad, onAudioElementChange])

  const seekToSeconds = useCallback(
    (target: number) => {
      const audio = audioRef.current
      if (!audio || !Number.isFinite(duration) || duration <= 0) {
        return
      }
      const clamped = Math.min(duration, Math.max(0, target))
      audio.currentTime = clamped
      setCurrentTime(clamped)
      if (clamped < duration) {
        setIsEnded(false)
      }
    },
    [duration],
  )

  const seekFromPointer = useCallback(
    (clientX: number) => {
      const track = waveformRef.current
      if (!track || !Number.isFinite(duration) || duration <= 0) {
        return
      }
      const rect = track.getBoundingClientRect()
      if (rect.width <= 0) {
        return
      }
      const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width))
      seekToSeconds(ratio * duration)
    },
    [duration, seekToSeconds],
  )

  const handleTogglePlay = async () => {
    if (!audioUrl) {
      onRequestGenerate()
      return
    }
    const audio = audioRef.current
    if (!audio) {
      return
    }
    if (isPlaying) {
      audio.pause()
      return
    }
    if (isEnded || (duration > 0 && currentTime >= duration - 0.15)) {
      audio.currentTime = 0
      setCurrentTime(0)
      setIsEnded(false)
    }
    try {
      await audio.play()
    } catch {
      // Browser rejected playback or element errored; error handler covers failures.
    }
  }

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (!audioUrl || duration <= 0) {
      return
    }
    event.preventDefault()
    isSeekingRef.current = true
    event.currentTarget.setPointerCapture(event.pointerId)
    seekFromPointer(event.clientX)
  }

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (!isSeekingRef.current) {
      return
    }
    seekFromPointer(event.clientX)
  }

  const handlePointerUp = (event: PointerEvent<HTMLDivElement>) => {
    if (!isSeekingRef.current) {
      return
    }
    isSeekingRef.current = false
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
  }

  const handleWaveformKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!audioUrl) {
      return
    }
    const step = event.shiftKey ? 15 : 5
    switch (event.key) {
      case 'ArrowLeft':
        event.preventDefault()
        seekToSeconds(currentTime - step)
        break
      case 'ArrowRight':
        event.preventDefault()
        seekToSeconds(currentTime + step)
        break
      case 'Home':
        event.preventDefault()
        seekToSeconds(0)
        break
      case 'End':
        event.preventDefault()
        seekToSeconds(duration)
        break
      case ' ':
      case 'Enter':
        event.preventDefault()
        void handleTogglePlay()
        break
      default:
        break
    }
  }

  if (staleNotice) {
    return (
      <div className="recap-player" role="region" aria-label={ariaLabel}>
        <div className="recap-player-header">
          <span className="recap-player-label">
            <IconHeadphones size={15} />
            <span>{label}</span>
          </span>
        </div>
        <p className="recap-player-hint">{staleNotice}</p>
      </div>
    )
  }

  const progressPct =
    duration > 0 ? Math.min(100, Math.max(0, (currentTime / duration) * 100)) : 0
  const hasAudio = Boolean(audioUrl)
  const canSeek = hasAudio && duration > 0

  const statusText = isGenerating
    ? generatingText
    : errorMessage
      ? 'Unavailable'
      : isBuffering
        ? 'Buffering…'
        : isPlaying
          ? 'Playing'
          : isEnded
            ? 'Finished'
            : hasAudio
              ? 'Ready'
              : ''

  const playButtonLabel = isPlaying
    ? 'Pause voice recap'
    : isEnded
      ? 'Replay voice recap'
      : 'Play voice recap'

  return (
    <div className="recap-player" role="region" aria-label={ariaLabel}>
      <div className="recap-player-header">
        <span className="recap-player-label">
          <IconHeadphones size={15} />
          <span>{label}</span>
        </span>
        {statusText && (
          <span
            className={`recap-player-status ${errorMessage ? 'is-error' : ''}`}
            aria-live="polite"
          >
            {statusText}
          </span>
        )}
      </div>

      {hasAudio ? (
        <>
          <audio
            ref={audioRef}
            className="recap-player-audio-el"
            preload={preload}
            src={audioUrl!}
            onLoadStart={onLoadStart}
            onLoadedMetadata={(event) => {
              const nextDuration = event.currentTarget.duration
              if (Number.isFinite(nextDuration) && nextDuration > 0) {
                setDuration(nextDuration)
              }
              onLoadedMetadata?.(event)
            }}
            onDurationChange={(event) => {
              const nextDuration = event.currentTarget.duration
              if (Number.isFinite(nextDuration) && nextDuration > 0) {
                setDuration(nextDuration)
              }
            }}
            onCanPlay={(event) => {
              setIsBuffering(false)
              onCanPlay?.(event)
            }}
            onWaiting={(event) => {
              setIsBuffering(true)
              onWaiting?.(event)
            }}
            onStalled={(event) => {
              onStalled?.(event)
            }}
            onTimeUpdate={(event) => {
              if (!isSeekingRef.current) {
                setCurrentTime(event.currentTarget.currentTime)
              }
            }}
            onPlaying={(event) => {
              setIsBuffering(false)
              setIsPlaying(true)
              setIsEnded(false)
              onPlaying?.(event)
            }}
            onPause={() => {
              setIsPlaying(false)
            }}
            onEnded={(event) => {
              setIsPlaying(false)
              setIsEnded(true)
              if (
                Number.isFinite(event.currentTarget.duration) &&
                event.currentTarget.duration > 0
              ) {
                setCurrentTime(event.currentTarget.duration)
              }
              onEnded?.(event)
            }}
            onError={(event) => {
              setIsPlaying(false)
              setIsBuffering(false)
              onError?.(event)
            }}
          />

          <div className="recap-player-body">
            <button
              type="button"
              className="recap-player-btn"
              onClick={() => void handleTogglePlay()}
              aria-label={playButtonLabel}
              disabled={disabled || isGenerating}
            >
              {isBuffering ? (
                <span className="spinner" aria-hidden="true" />
              ) : isPlaying ? (
                <IconPause size={15} />
              ) : isEnded ? (
                <IconRotateCcw size={15} />
              ) : (
                <IconPlay size={15} className="is-play-icon" />
              )}
            </button>

            <div className="recap-player-track-col">
              <div
                ref={waveformRef}
                className={`recap-waveform ${isPlaying ? 'is-playing' : ''} ${canSeek ? '' : 'is-disabled'}`}
                style={{ '--progress': `${progressPct}%` } as CSSProperties}
                role="slider"
                tabIndex={canSeek ? 0 : -1}
                aria-label="Audio playback position"
                aria-valuemin={0}
                aria-valuemax={Math.max(0, Math.round(duration))}
                aria-valuenow={Math.round(currentTime)}
                aria-valuetext={`${formatTime(currentTime)} of ${formatTime(duration)}`}
                aria-disabled={!canSeek}
                onPointerDown={handlePointerDown}
                onPointerMove={handlePointerMove}
                onPointerUp={handlePointerUp}
                onPointerCancel={handlePointerUp}
                onKeyDown={handleWaveformKeyDown}
              >
                <div className="recap-waveform-layer" aria-hidden="true">
                  {WAVE_BARS.map((height, idx) => (
                    <span
                      key={idx}
                      className="recap-wave-bar"
                      style={
                        {
                          height: `${height}%`,
                          '--bar-delay': `${(idx % 6) * 140}ms`,
                        } as CSSProperties
                      }
                    />
                  ))}
                </div>
                <div
                  className="recap-waveform-layer recap-waveform-layer--played"
                  aria-hidden="true"
                >
                  {WAVE_BARS.map((height, idx) => (
                    <span
                      key={idx}
                      className="recap-wave-bar"
                      style={
                        {
                          height: `${height}%`,
                          '--bar-delay': `${(idx % 6) * 140}ms`,
                        } as CSSProperties
                      }
                    />
                  ))}
                </div>
              </div>

              <div className="recap-player-times">
                <span>{formatTime(currentTime)}</span>
                <span>{duration > 0 ? formatTime(duration) : '--:--'}</span>
              </div>
            </div>
          </div>
        </>
      ) : (
        <div className="recap-player-idle-row">
          <p className="recap-player-hint">
            {isGenerating
              ? 'Generating spoken audio for this recap…'
              : errorMessage
                ? 'Could not load voice recap audio.'
                : 'Generate a narrated version of this recap.'}
          </p>
          {!errorMessage && (
            <button
              type="button"
              className="reader-btn reader-btn-compact"
              onClick={onRequestGenerate}
              disabled={disabled || isGenerating}
            >
              {isGenerating ? (
                <>
                  <span className="spinner" aria-hidden="true" />
                  <span>{generatingText}</span>
                </>
              ) : (
                'Listen'
              )}
            </button>
          )}
        </div>
      )}

      {errorMessage && (
        <div className="recap-player-error" role="alert">
          <p>{errorMessage}</p>
          <button
            type="button"
            className="reader-btn reader-btn-compact"
            onClick={onRequestGenerate}
            disabled={isGenerating || disabled}
          >
            Retry audio
          </button>
        </div>
      )}
    </div>
  )
}
