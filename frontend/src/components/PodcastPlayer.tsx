import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  fetchAuthenticatedAudioBlob,
  type PodcastPlaybackResponse,
  type PodcastPlaybackSegment,
} from '../services/podcasts'
import {
  IconChevronLeft,
  IconChevronRight,
  IconPause,
  IconPlay,
} from './Icons'

const PLAYBACK_SPEEDS = [0.75, 1, 1.25, 1.5, 2] as const
const SPEAKER_PAUSE_MS = 220

interface StoredPlaybackPosition {
  segmentIndex: number
  partIndex: number
  partTime: number
}

function posStorageKey(episodeId: string): string {
  return `inkwhisper-podcast-pos:${episodeId}`
}

function loadSavedPosition(
  episodeId: string,
  segments: PodcastPlaybackSegment[],
): StoredPlaybackPosition | null {
  try {
    const raw = window.localStorage.getItem(posStorageKey(episodeId))
    if (!raw) {
      return null
    }
    const parsed = JSON.parse(raw) as Partial<StoredPlaybackPosition>
    if (
      typeof parsed.segmentIndex !== 'number' ||
      typeof parsed.partIndex !== 'number' ||
      typeof parsed.partTime !== 'number'
    ) {
      return null
    }
    const seg = segments[parsed.segmentIndex]
    if (!seg || !seg.parts[parsed.partIndex]) {
      return null
    }
    return {
      segmentIndex: parsed.segmentIndex,
      partIndex: parsed.partIndex,
      partTime: Math.max(0, parsed.partTime),
    }
  } catch {
    return null
  }
}

function savePosition(episodeId: string, pos: StoredPlaybackPosition): void {
  try {
    window.localStorage.setItem(posStorageKey(episodeId), JSON.stringify(pos))
  } catch {
    // Ignore storage quota errors.
  }
}

function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) {
    return '0:00'
  }
  const whole = Math.floor(seconds)
  const hrs = Math.floor(whole / 3600)
  const mins = Math.floor((whole % 3600) / 60)
  const secs = whole % 60
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
  }
  return `${mins}:${String(secs).padStart(2, '0')}`
}

interface PodcastPlayerProps {
  playback: PodcastPlaybackResponse
  onRefreshPlayback: () => Promise<PodcastPlaybackResponse | null>
}

export function PodcastPlayer({ playback, onRefreshPlayback }: PodcastPlayerProps) {
  const segments = playback.segments
  const acts = playback.acts

  const initialPos = useMemo(
    () => loadSavedPosition(playback.episode_id, segments),
    // Only compute once per episode load.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [playback.episode_id],
  )

  const [segIdx, setSegIdx] = useState<number>(initialPos?.segmentIndex ?? 0)
  const [partIdx, setPartIdx] = useState<number>(initialPos?.partIndex ?? 0)
  const [partTime, setPartTime] = useState<number>(initialPos?.partTime ?? 0)
  const [isPlaying, setIsPlaying] = useState(false)
  const [isLoadingPart, setIsLoadingPart] = useState(false)
  const [speed, setSpeed] = useState<number>(1)
  const [playerError, setPlayerError] = useState<string | null>(null)
  const [resumedNotice, setResumedNotice] = useState<boolean>(
    Boolean(initialPos && (initialPos.segmentIndex > 0 || initialPos.partTime > 2)),
  )

  const audioRef = useRef<HTMLAudioElement | null>(null)
  const objectUrlRef = useRef<string | null>(null)
  const pendingSeekRef = useRef<number | null>(initialPos?.partTime ?? null)
  const autoPlayAfterLoadRef = useRef<boolean>(false)
  const pauseTimerRef = useRef<number | null>(null)
  const refreshedOnceRef = useRef<boolean>(false)
  const activeTurnRef = useRef<HTMLButtonElement | null>(null)
  const userScrollingRef = useRef<boolean>(false)
  const scrollTimerRef = useRef<number | null>(null)

  const activeSegment = segments[segIdx] ?? segments[0]
  const activePart = activeSegment?.parts[partIdx] ?? activeSegment?.parts[0]

  const revokeCurrentBlob = useCallback(() => {
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = null
    }
  }, [])

  const clearPauseTimer = useCallback(() => {
    if (pauseTimerRef.current !== null) {
      window.clearTimeout(pauseTimerRef.current)
      pauseTimerRef.current = null
    }
  }, [])

  // Compute exact segment elapsed time (sum of completed parts + current partTime)
  // and exact episode elapsed time from manifest actual durations.
  const segmentElapsed = useMemo(() => {
    if (!activeSegment) {
      return 0
    }
    let prior = 0
    for (let i = 0; i < partIdx; i += 1) {
      prior += activeSegment.parts[i]?.duration_seconds ?? 0
    }
    return Math.min(activeSegment.duration_seconds, prior + partTime)
  }, [activeSegment, partIdx, partTime])

  const episodeElapsed = useMemo(() => {
    if (!activeSegment) {
      return 0
    }
    return Math.min(
      playback.duration_seconds,
      activeSegment.start_offset_seconds + segmentElapsed,
    )
  }, [activeSegment, playback.duration_seconds, segmentElapsed])

  const activeActIndex = activeSegment?.act_index ?? 0
  const activeAct = acts.find((a) => a.act_index === activeActIndex) ?? acts[0]

  // Persist position periodically and on part/segment changes.
  useEffect(() => {
    savePosition(playback.episode_id, {
      segmentIndex: segIdx,
      partIndex: partIdx,
      partTime,
    })
  }, [playback.episode_id, segIdx, partIdx, partTime])

  // Load current part audio whenever segment, part, or URL changes.
  useEffect(() => {
    const audio = audioRef.current
    if (!audio || !activePart) {
      return
    }
    let cancelled = false
    setPlayerError(null)

    const assignSource = async () => {
      if (playback.storage_mode === 'authenticated_stream') {
        setIsLoadingPart(true)
        try {
          const blobUrl = await fetchAuthenticatedAudioBlob(activePart.audio_url)
          if (cancelled) {
            URL.revokeObjectURL(blobUrl)
            return
          }
          revokeCurrentBlob()
          objectUrlRef.current = blobUrl
          audio.src = blobUrl
          audio.load()
        } catch (err) {
          if (!cancelled) {
            setIsLoadingPart(false)
            setIsPlaying(false)
            setPlayerError(err instanceof Error ? err.message : 'Unable to load audio.')
          }
        }
      } else {
        revokeCurrentBlob()
        setIsLoadingPart(true)
        // Proactively refresh signed URL if within 30s of expiry.
        if (activePart.expires_at) {
          const expMs = Date.parse(activePart.expires_at)
          if (Number.isFinite(expMs) && expMs - Date.now() < 30_000 && !refreshedOnceRef.current) {
            refreshedOnceRef.current = true
            await onRefreshPlayback()
            return
          }
        }
        audio.src = activePart.audio_url
        audio.load()
      }
    }

    void assignSource()

    return () => {
      cancelled = true
    }
  }, [activePart, onRefreshPlayback, playback.storage_mode, revokeCurrentBlob])

  // Sync playback rate.
  useEffect(() => {
    if (audioRef.current) {
      audioRef.current.playbackRate = speed
    }
  }, [speed])

  // Clean up timers & blob URLs on unmount.
  useEffect(() => {
    const audioEl = audioRef.current
    return () => {
      clearPauseTimer()
      if (scrollTimerRef.current !== null) {
        window.clearTimeout(scrollTimerRef.current)
      }
      revokeCurrentBlob()
      if (audioEl) {
        audioEl.pause()
        audioEl.removeAttribute('src')
      }
    }
  }, [clearPauseTimer, revokeCurrentBlob])

  // Keep active transcript turn visible without fighting manual scrolling.
  useEffect(() => {
    if (!userScrollingRef.current && activeTurnRef.current) {
      activeTurnRef.current.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    }
  }, [segIdx])

  const jumpTo = useCallback(
    (targetSeg: number, targetPart = 0, targetPartTime = 0, shouldPlay?: boolean) => {
      clearPauseTimer()
      const boundedSeg = Math.max(0, Math.min(segments.length - 1, targetSeg))
      const seg = segments[boundedSeg]
      if (!seg) {
        return
      }
      const boundedPart = Math.max(0, Math.min(seg.parts.length - 1, targetPart))
      pendingSeekRef.current = Math.max(0, targetPartTime)
      autoPlayAfterLoadRef.current = shouldPlay ?? isPlaying
      setResumedNotice(false)

      if (boundedSeg === segIdx && boundedPart === partIdx && audioRef.current) {
        audioRef.current.currentTime = Math.max(0, targetPartTime)
        setPartTime(Math.max(0, targetPartTime))
        if (shouldPlay) {
          void audioRef.current.play().catch(() => setIsPlaying(false))
        }
        return
      }

      setSegIdx(boundedSeg)
      setPartIdx(boundedPart)
      setPartTime(Math.max(0, targetPartTime))
    },
    [clearPauseTimer, isPlaying, partIdx, segIdx, segments],
  )

  const handleTogglePlay = useCallback(() => {
    const audio = audioRef.current
    if (!audio) {
      return
    }
    clearPauseTimer()
    setResumedNotice(false)
    if (isPlaying) {
      audio.pause()
      setIsPlaying(false)
      autoPlayAfterLoadRef.current = false
    } else {
      refreshedOnceRef.current = false
      autoPlayAfterLoadRef.current = true
      void audio
        .play()
        .then(() => setIsPlaying(true))
        .catch(() => {
          setIsPlaying(false)
          setPlayerError('Tap play again to start audio playback.')
        })
    }
  }, [clearPauseTimer, isPlaying])

  const handleSkipSeconds = useCallback(
    (delta: number) => {
      const targetGlobal = Math.max(
        0,
        Math.min(playback.duration_seconds, episodeElapsed + delta),
      )
      // Locate target segment & part from actual manifest durations.
      for (let s = 0; s < segments.length; s += 1) {
        const seg = segments[s]
        const segEnd = seg.start_offset_seconds + seg.duration_seconds
        if (targetGlobal <= segEnd || s === segments.length - 1) {
          let local = Math.max(0, targetGlobal - seg.start_offset_seconds)
          for (let p = 0; p < seg.parts.length; p += 1) {
            const pDur = seg.parts[p].duration_seconds
            if (local <= pDur || p === seg.parts.length - 1) {
              jumpTo(s, p, Math.min(local, pDur))
              return
            }
            local -= pDur
          }
        }
      }
    },
    [episodeElapsed, jumpTo, playback.duration_seconds, segments],
  )

  const handleSeekWithinSegment = useCallback(
    (localSeconds: number) => {
      if (!activeSegment) {
        return
      }
      let remaining = Math.max(0, Math.min(activeSegment.duration_seconds, localSeconds))
      for (let p = 0; p < activeSegment.parts.length; p += 1) {
        const pDur = activeSegment.parts[p].duration_seconds
        if (remaining <= pDur || p === activeSegment.parts.length - 1) {
          jumpTo(segIdx, p, Math.min(remaining, pDur))
          return
        }
        remaining -= pDur
      }
    },
    [activeSegment, jumpTo, segIdx],
  )

  const handleAudioEnded = useCallback(() => {
    if (!activeSegment) {
      return
    }
    if (partIdx + 1 < activeSegment.parts.length) {
      // Seamless next subchunk of the same speaker turn.
      autoPlayAfterLoadRef.current = true
      pendingSeekRef.current = 0
      setPartIdx(partIdx + 1)
      setPartTime(0)
      return
    }

    if (segIdx + 1 < segments.length) {
      const nextSeg = segments[segIdx + 1]
      const speakerChanged = nextSeg.host_role !== activeSegment.host_role
      autoPlayAfterLoadRef.current = true
      pendingSeekRef.current = 0
      if (speakerChanged) {
        pauseTimerRef.current = window.setTimeout(() => {
          pauseTimerRef.current = null
          setSegIdx(segIdx + 1)
          setPartIdx(0)
          setPartTime(0)
        }, SPEAKER_PAUSE_MS)
      } else {
        setSegIdx(segIdx + 1)
        setPartIdx(0)
        setPartTime(0)
      }
      return
    }

    // Episode complete.
    setIsPlaying(false)
    autoPlayAfterLoadRef.current = false
  }, [activeSegment, partIdx, segIdx, segments])

  const handleAudioError = useCallback(async () => {
    setIsLoadingPart(false)
    if (playback.storage_mode === 'signed_url' && !refreshedOnceRef.current) {
      refreshedOnceRef.current = true
      const refreshed = await onRefreshPlayback()
      if (refreshed) {
        return
      }
    }
    setIsPlaying(false)
    setPlayerError('Playback error on this segment. Try refreshing the episode.')
  }, [onRefreshPlayback, playback.storage_mode])

  const handleLoadedMetadata = useCallback(() => {
    const audio = audioRef.current
    if (!audio) {
      return
    }
    setIsLoadingPart(false)
    audio.playbackRate = speed
    if (pendingSeekRef.current !== null) {
      const target = Math.min(
        pendingSeekRef.current,
        Number.isFinite(audio.duration) ? audio.duration : pendingSeekRef.current,
      )
      audio.currentTime = Math.max(0, target)
      setPartTime(Math.max(0, target))
      pendingSeekRef.current = null
    }
    if (autoPlayAfterLoadRef.current) {
      void audio
        .play()
        .then(() => setIsPlaying(true))
        .catch(() => setIsPlaying(false))
    }
  }, [speed])

  const handleTranscriptScroll = useCallback(() => {
    userScrollingRef.current = true
    if (scrollTimerRef.current !== null) {
      window.clearTimeout(scrollTimerRef.current)
    }
    scrollTimerRef.current = window.setTimeout(() => {
      userScrollingRef.current = false
    }, 5000)
  }, [])

  const progressPct =
    playback.duration_seconds > 0
      ? Math.min(100, (episodeElapsed / playback.duration_seconds) * 100)
      : 0

  return (
    <div className="ps-player-layout">
      <audio
        ref={audioRef}
        preload="auto"
        onLoadedMetadata={handleLoadedMetadata}
        onTimeUpdate={(e) => setPartTime(e.currentTarget.currentTime)}
        onEnded={handleAudioEnded}
        onError={() => void handleAudioError()}
      />

      {/* Sticky Editorial Audio Deck */}
      <section className="ps-deck" aria-label="Podcast audio player">
        <div className="ps-deck-meta">
          <div className="ps-now-playing">
            <span className="ps-eyebrow">
              {activeAct ? `Act ${activeAct.act_index + 1} · ${activeAct.title}` : 'Now playing'}
            </span>
            <h2 className="ps-episode-title">{playback.title || 'Podcast Episode'}</h2>
            {activeSegment && (
              <p className="ps-current-speaker">
                <span className={`ps-host-dot ps-dot-${activeSegment.host_role}`} aria-hidden="true" />
                <strong>{activeSegment.host_name}</strong>
                <span className="ps-speaker-meta">
                  Turn {activeSegment.segment_index + 1} of {playback.segment_count}
                  {activeSegment.parts.length > 1
                    ? ` · Part ${partIdx + 1}/${activeSegment.parts.length}`
                    : ''}
                </span>
              </p>
            )}
          </div>
          {resumedNotice && (
            <span className="ps-resume-pill">Resumed saved position</span>
          )}
        </div>

        {/* Episode timeline bar */}
        <div className="ps-overall-track" aria-hidden="true">
          <div className="ps-overall-fill" style={{ width: `${progressPct}%` }} />
        </div>

        {/* Seek within current segment */}
        <div className="ps-scrubber-row">
          <span className="ps-time">{formatClock(episodeElapsed)}</span>
          <input
            type="range"
            className="ps-seek"
            min={0}
            max={activeSegment?.duration_seconds || 1}
            step={0.1}
            value={Math.min(segmentElapsed, activeSegment?.duration_seconds || 1)}
            onChange={(e) => handleSeekWithinSegment(Number(e.target.value))}
            aria-label="Seek within current dialogue segment"
          />
          <span className="ps-time">{formatClock(playback.duration_seconds)}</span>
        </div>

        <div className="ps-controls-row">
          <div className="ps-transport">
            <button
              type="button"
              className="ps-icon-btn"
              onClick={() => jumpTo(segIdx - 1, 0, 0)}
              disabled={segIdx <= 0}
              aria-label="Previous dialogue segment"
              title="Previous segment"
            >
              <IconChevronLeft size={18} />
            </button>
            <button
              type="button"
              className="ps-skip-btn"
              onClick={() => handleSkipSeconds(-15)}
              aria-label="Back 15 seconds"
            >
              −15s
            </button>
            <button
              type="button"
              className="ps-play-btn"
              onClick={handleTogglePlay}
              disabled={isLoadingPart}
              aria-label={isPlaying ? 'Pause episode' : 'Play episode'}
            >
              {isLoadingPart ? (
                <span className="spinner" aria-hidden="true" />
              ) : isPlaying ? (
                <IconPause size={18} />
              ) : (
                <IconPlay size={18} />
              )}
            </button>
            <button
              type="button"
              className="ps-skip-btn"
              onClick={() => handleSkipSeconds(15)}
              aria-label="Forward 15 seconds"
            >
              +15s
            </button>
            <button
              type="button"
              className="ps-icon-btn"
              onClick={() => jumpTo(segIdx + 1, 0, 0)}
              disabled={segIdx >= segments.length - 1}
              aria-label="Next dialogue segment"
              title="Next segment"
            >
              <IconChevronRight size={18} />
            </button>
          </div>

          <div className="ps-speed-group" role="group" aria-label="Playback speed">
            {PLAYBACK_SPEEDS.map((val) => (
              <button
                key={val}
                type="button"
                className={`ps-speed-btn ${speed === val ? 'is-active' : ''}`}
                onClick={() => setSpeed(val)}
                aria-pressed={speed === val}
              >
                {val}×
              </button>
            ))}
          </div>
        </div>

        {playerError && (
          <p className="ps-player-error" role="alert">
            {playerError}
          </p>
        )}

        {/* Act / chapter jump pills */}
        {acts.length > 0 && (
          <nav className="ps-acts-nav" aria-label="Episode acts">
            {acts.map((act) => {
              const firstSeg = act.segment_indices[0] ?? 0
              const isCurrent = act.act_index === activeActIndex
              return (
                <button
                  key={act.act_index}
                  type="button"
                  className={`ps-act-pill ${isCurrent ? 'is-active' : ''}`}
                  onClick={() => jumpTo(firstSeg, 0, 0, true)}
                >
                  <span>Act {act.act_index + 1}</span>
                  <span className="ps-act-pill-time">{formatClock(act.start_offset_seconds)}</span>
                </button>
              )
            })}
          </nav>
        )}
      </section>

      {/* Synchronized Transcript */}
      <section
        className="ps-transcript"
        aria-label="Synchronized episode transcript"
        onScroll={handleTranscriptScroll}
      >
        <div className="ps-transcript-head">
          <h3>Transcript</h3>
          <span>Synced to actual audio timestamps</span>
        </div>

        {acts.map((act) => {
          const actSegments = segments.filter((s) => s.act_index === act.act_index)
          return (
            <div key={act.act_index} className="ps-transcript-act">
              <div className="ps-act-divider">
                <span className="ps-act-label">Act {act.act_index + 1}</span>
                <h4>{act.title}</h4>
                <span className="ps-act-time">{formatClock(act.start_offset_seconds)}</span>
              </div>

              <div className="ps-turns">
                {actSegments.map((seg) => {
                  const isActive = seg.segment_index === segIdx
                  return (
                    <button
                      key={seg.segment_index}
                      ref={isActive ? activeTurnRef : null}
                      type="button"
                      className={`ps-turn ps-turn-${seg.host_role} ${isActive ? 'is-active' : ''}`}
                      onClick={() => jumpTo(seg.segment_index, 0, 0, true)}
                      aria-current={isActive ? 'true' : undefined}
                    >
                      <div className="ps-turn-header">
                        <span className="ps-turn-speaker">
                          <span
                            className={`ps-host-dot ps-dot-${seg.host_role}`}
                            aria-hidden="true"
                          />
                          {seg.host_name}
                          <span className="ps-turn-role">
                            {seg.host_role === 'host_a' ? 'The Analyst' : 'The Curious Reader'}
                          </span>
                        </span>
                        <span className="ps-turn-offset">
                          {formatClock(seg.start_offset_seconds)}
                        </span>
                      </div>
                      <p className="ps-turn-text">{seg.text}</p>
                    </button>
                  )
                })}
              </div>
            </div>
          )
        })}
      </section>
    </div>
  )
}
