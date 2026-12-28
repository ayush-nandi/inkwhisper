import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { BrandMark } from '../components/BrandMark'
import {
  IconAlert,
  IconArrowLeft,
  IconCheck,
  IconHeadphones,
  IconMoon,
  IconSun,
} from '../components/Icons'
import { PodcastPlayer } from '../components/PodcastPlayer'
import { useAuth } from '../hooks/useAuth'
import { ApiError } from '../services/books'
import {
  advancePodcastEpisode,
  createOrGetPodcastEpisode,
  fetchPodcastEpisodes,
  fetchPodcastEpisodeStatus,
  fetchPodcastOptions,
  fetchPodcastPlayback,
  type PodcastDurationPreset,
  type PodcastEpisodeStatus,
  type PodcastOptionsResponse,
  type PodcastPlaybackResponse,
} from '../services/podcasts'
import './PodcastStudioPage.css'

const THEME_STORAGE_KEY = 'inkwhisper-reader-theme'
const POLL_DELAY_MS = 3500
const ADVANCE_DELAY_MS = 350

const PRESET_CARDS: Array<{
  id: PodcastDurationPreset
  title: string
  range: string
  summary: string
}> = [
  {
    id: 'short',
    title: 'Short',
    range: '5–8 min',
    summary: 'Two crisp acts covering premise, defining tension, and the ending.',
  },
  {
    id: 'medium',
    title: 'Medium',
    range: '10–15 min',
    summary: 'Three acts unpacking motivations, motifs, and competing readings.',
  },
  {
    id: 'long',
    title: 'Long',
    range: '20–30 min',
    summary: 'Five-act literary deep dive into craft, arcs, twists, and legacy.',
  },
]

function formatDurationBadge(seconds: number | null): string {
  if (!seconds || !Number.isFinite(seconds) || seconds <= 0) {
    return '—'
  }
  const mins = Math.floor(seconds / 60)
  const secs = Math.round(seconds % 60)
  return `${mins}:${String(secs).padStart(2, '0')}`
}

function stageLabel(status: string): string {
  switch (status) {
    case 'queued':
      return 'Queued — ready to write script'
    case 'summarizing':
      return 'Summarizing full book'
    case 'scripting':
      return 'Writing two-host script'
    case 'synthesizing':
      return 'Recording voice segments'
    case 'finalizing':
      return 'Assembling episode playlist'
    case 'ready':
      return 'Ready to listen'
    case 'failed':
      return 'Paused on error'
    default:
      return status
  }
}

export function PodcastStudioPage() {
  const { bookId } = useParams<{ bookId: string }>()
  const { user, loading: authLoading } = useAuth()

  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    try {
      return window.localStorage.getItem(THEME_STORAGE_KEY) === 'dark' ? 'dark' : 'light'
    } catch {
      return 'light'
    }
  })

  const [options, setOptions] = useState<PodcastOptionsResponse | null>(null)
  const [episodes, setEpisodes] = useState<PodcastEpisodeStatus[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)

  const [selectedPreset, setSelectedPreset] = useState<PodcastDurationPreset>('medium')
  const [selectedLanguage, setSelectedLanguage] = useState<string>('en-IN')

  const [activeEpisode, setActiveEpisode] = useState<PodcastEpisodeStatus | null>(null)
  const [playback, setPlayback] = useState<PodcastPlaybackResponse | null>(null)
  const [loadingPlayback, setLoadingPlayback] = useState(false)

  const [isAdvancing, setIsAdvancing] = useState(false)
  const [statusMessage, setStatusMessage] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const mountedRef = useRef(true)
  const runTokenRef = useRef(0)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      runTokenRef.current += 1
    }
  }, [])

  const toggleTheme = useCallback(() => {
    setTheme((prev) => {
      const next = prev === 'light' ? 'dark' : 'light'
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, next)
      } catch {
        // ignore storage failures
      }
      return next
    })
  }, [])

  const upsertEpisode = useCallback((updated: PodcastEpisodeStatus) => {
    setEpisodes((prev) => {
      const idx = prev.findIndex((item) => item.episode_id === updated.episode_id)
      if (idx === -1) {
        return [updated, ...prev]
      }
      const next = [...prev]
      next[idx] = updated
      return next
    })
  }, [])

  const loadPlayback = useCallback(
    async (episodeId: string): Promise<PodcastPlaybackResponse | null> => {
      if (!bookId) {
        return null
      }
      setLoadingPlayback(true)
      setActionError(null)
      try {
        const data = await fetchPodcastPlayback(bookId, episodeId)
        if (!mountedRef.current) {
          return null
        }
        setPlayback(data)
        return data
      } catch (err) {
        if (!mountedRef.current) {
          return null
        }
        setActionError(err instanceof Error ? err.message : 'Unable to load playback.')
        return null
      } finally {
        if (mountedRef.current) {
          setLoadingPlayback(false)
        }
      }
    },
    [bookId],
  )

  const runBoundedLoop = useCallback(
    async (initial: PodcastEpisodeStatus, loopOptions?: { retryFailed?: boolean }) => {
      if (!bookId) {
        return
      }
      const token = (runTokenRef.current += 1)
      setIsAdvancing(true)
      setActionError(null)
      setPlayback(null)
      setActiveEpisode(initial)
      upsertEpisode(initial)

      let current = initial
      let allowFailedOnce = Boolean(loopOptions?.retryFailed)
      try {
        while (mountedRef.current && runTokenRef.current === token) {
          if (current.status === 'ready') {
            setStatusMessage('Episode ready.')
            await loadPlayback(current.episode_id)
            break
          }
          if (current.status === 'failed') {
            if (!allowFailedOnce) {
              setActionError(current.error_message || 'Generation paused on an error.')
              break
            }
            // User explicitly clicked Retry / Resume on a failed episode: send one
            // advance request, then resume stopping on any subsequent 'failed' state.
            allowFailedOnce = false
          }

          setStatusMessage(
            current.status === 'failed'
              ? 'Retrying from saved progress…'
              : stageLabel(current.status),
          )
          try {
            const step = await advancePodcastEpisode(bookId, current.episode_id, {
              max_segments: 3,
              max_subchunks: 6,
            })
            if (!mountedRef.current || runTokenRef.current !== token) {
              break
            }
            current = step.episode
            setActiveEpisode(current)
            upsertEpisode(current)

            if (current.status === 'ready') {
              setStatusMessage('Episode ready.')
              await loadPlayback(current.episode_id)
              break
            }
            if (!step.needs_more_processing) {
              break
            }
            await new Promise((r) => window.setTimeout(r, ADVANCE_DELAY_MS))
          } catch (err) {
            if (!mountedRef.current || runTokenRef.current !== token) {
              break
            }
            if (err instanceof ApiError && err.status === 409) {
              // Active lease held by another invocation — poll politely instead of hammering.
              setStatusMessage('Another session is advancing this episode. Checking progress…')
              await new Promise((r) => window.setTimeout(r, POLL_DELAY_MS))
              const polled = await fetchPodcastEpisodeStatus(bookId, current.episode_id)
              if (!mountedRef.current || runTokenRef.current !== token) {
                break
              }
              current = polled
              setActiveEpisode(current)
              upsertEpisode(current)
              continue
            }
            setActionError(
              err instanceof Error
                ? err.message
                : 'Connection interrupted. Progress is saved — resume anytime.',
            )
            // Refresh persisted state so UI shows exact last saved progress.
            try {
              const refreshed = await fetchPodcastEpisodeStatus(bookId, current.episode_id)
              if (mountedRef.current) {
                setActiveEpisode(refreshed)
                upsertEpisode(refreshed)
              }
            } catch {
              // keep last known snapshot
            }
            break
          }
        }
      } finally {
        if (mountedRef.current && runTokenRef.current === token) {
          setIsAdvancing(false)
        }
      }
    },
    [bookId, loadPlayback, upsertEpisode],
  )

  useEffect(() => {
    if (!bookId || authLoading) {
      return
    }
    let cancelled = false
    const loadInitial = async () => {
      setLoading(true)
      setLoadError(null)
      try {
        const [opts, list] = await Promise.all([
          fetchPodcastOptions(bookId),
          fetchPodcastEpisodes(bookId),
        ])
        if (cancelled) {
          return
        }
        setOptions(opts)
        setSelectedLanguage(opts.default_language_code)
        setEpisodes(list)

        const firstReady = list.find((ep) => ep.status === 'ready')
        if (firstReady) {
          setActiveEpisode(firstReady)
          void loadPlayback(firstReady.episode_id)
        } else if (list.length > 0) {
          setActiveEpisode(list[0])
        }
      } catch (err) {
        if (!cancelled) {
          setLoadError(err instanceof Error ? err.message : 'Unable to load Podcast Studio.')
        }
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    }
    void loadInitial()
    return () => {
      cancelled = true
    }
  }, [authLoading, bookId, loadPlayback])

  const selectedLanguageOption = options?.languages.find((l) => l.code === selectedLanguage)
  const matchingExisting = episodes.find(
    (ep) => ep.duration_preset === selectedPreset && ep.language_code === selectedLanguage,
  )

  const handleStartOrOpen = async () => {
    if (!bookId || !options?.eligible || isAdvancing) {
      return
    }
    setActionError(null)
    try {
      const ep = await createOrGetPodcastEpisode(bookId, {
        duration_preset: selectedPreset,
        language_code: selectedLanguage,
      })
      upsertEpisode(ep)
      setActiveEpisode(ep)
      if (ep.status === 'ready') {
        await loadPlayback(ep.episode_id)
        return
      }
      void runBoundedLoop(ep, { retryFailed: ep.status === 'failed' })
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Could not start podcast generation.')
    }
  }

  const handleOpenHistoryEpisode = (ep: PodcastEpisodeStatus) => {
    runTokenRef.current += 1
    setIsAdvancing(false)
    setActionError(null)
    setActiveEpisode(ep)
    if (ep.status === 'ready') {
      void loadPlayback(ep.episode_id)
    } else {
      setPlayback(null)
    }
  }

  if (authLoading || loading) {
    return (
      <div className={`ps-shell ${theme === 'dark' ? 'ps-theme-dark' : ''}`}>
        <div className="ps-center-state">
          <span className="spinner" aria-hidden="true" />
          <p>Opening Podcast Studio…</p>
        </div>
      </div>
    )
  }

  if (!user) {
    return (
      <div className={`ps-shell ${theme === 'dark' ? 'ps-theme-dark' : ''}`}>
        <div className="ps-center-state">
          <BrandMark size={28} />
          <h1>Sign in to open Podcast Studio</h1>
          <Link className="ps-primary-btn" to="/login">
            Log in
          </Link>
        </div>
      </div>
    )
  }

  if (loadError || !options) {
    return (
      <div className={`ps-shell ${theme === 'dark' ? 'ps-theme-dark' : ''}`}>
        <div className="ps-center-state" role="alert">
          <IconAlert size={22} />
          <h1>Podcast Studio unavailable</h1>
          <p>{loadError || 'This book could not be loaded.'}</p>
          <Link className="ps-secondary-btn" to="/">
            Back to library
          </Link>
        </div>
      </div>
    )
  }

  const progressPct =
    activeEpisode && activeEpisode.progress_total > 0
      ? Math.min(100, Math.round((activeEpisode.progress_current / activeEpisode.progress_total) * 100))
      : 0

  return (
    <div className={`ps-shell ${theme === 'dark' ? 'ps-theme-dark' : ''}`}>
      <header className="ps-topbar">
        <div className="ps-topbar-left">
          <Link
            to={
              options.book_format === 'pdf'
                ? `/pdf/${options.book_id}`
                : `/reader/${options.book_id}`
            }
            className="ps-back-link"
          >
            <IconArrowLeft size={15} />
            <span>Reader</span>
          </Link>
          <span className="ps-topbar-sep" aria-hidden="true" />
          <div className="ps-topbar-brand">
            <BrandMark size={18} />
            <span>Podcast Studio</span>
          </div>
        </div>

        <p className="ps-topbar-book" title={options.book_title}>
          {options.book_title}
        </p>

        <button
          type="button"
          className="ps-theme-btn"
          onClick={toggleTheme}
          aria-label={theme === 'dark' ? 'Switch to Paper theme' : 'Switch to Night theme'}
        >
          {theme === 'dark' ? <IconSun size={15} /> : <IconMoon size={15} />}
          <span>{theme === 'dark' ? 'Paper' : 'Night'}</span>
        </button>
      </header>

      <main className="ps-main">
        <section className="ps-hero">
          <span className="ps-eyebrow">
            <IconHeadphones size={13} />
            <span>Two-host audio companion</span>
          </span>
          <h1>{options.book_title}</h1>
          {options.book_author && <p className="ps-author">{options.book_author}</p>}
        </section>

        {!options.eligible ? (
          <section className="ps-locked-card" role="region" aria-label="Podcast Studio locked">
            <h2>Finish the book to unlock Podcast Studio</h2>
            <p>
              Podcast episodes discuss the complete book, including twists and the ending.
              Your saved reading progress is currently{' '}
              <strong>{options.progress_percent.toFixed(1)}%</strong> — reach{' '}
              <strong>{options.required_percent.toFixed(0)}%</strong> to generate an episode.
            </p>
            <div className="ps-lock-progress" aria-hidden="true">
              <div
                className="ps-lock-fill"
                style={{ width: `${Math.min(100, options.progress_percent)}%` }}
              />
            </div>
            <Link
              to={
                options.book_format === 'pdf'
                  ? `/pdf/${options.book_id}`
                  : `/reader/${options.book_id}`
              }
              className="ps-primary-btn"
            >
              Continue reading
            </Link>
          </section>
        ) : (
          <div className="ps-grid">
            {/* Left column: Episode Creator + History */}
            <aside className="ps-sidebar">
              <section className="ps-card" aria-label="Create a podcast episode">
                <h2>New episode</h2>

                <fieldset className="ps-fieldset">
                  <legend>Duration</legend>
                  <div className="ps-preset-list">
                    {PRESET_CARDS.map((card) => (
                      <button
                        key={card.id}
                        type="button"
                        className={`ps-preset-card ${selectedPreset === card.id ? 'is-selected' : ''}`}
                        onClick={() => setSelectedPreset(card.id)}
                        aria-pressed={selectedPreset === card.id}
                      >
                        <div className="ps-preset-top">
                          <strong>{card.title}</strong>
                          <span>{card.range}</span>
                        </div>
                        <p>{card.summary}</p>
                      </button>
                    ))}
                  </div>
                </fieldset>

                <label className="ps-field-label" htmlFor="podcast-lang-select">
                  Episode language
                </label>
                <select
                  id="podcast-lang-select"
                  className="ps-select"
                  value={selectedLanguage}
                  onChange={(e) => setSelectedLanguage(e.target.value)}
                  disabled={isAdvancing}
                >
                  {options.languages.map((lang) => (
                    <option key={lang.code} value={lang.code}>
                      {lang.native_name === lang.english_name
                        ? lang.english_name
                        : `${lang.native_name} — ${lang.english_name}`}
                    </option>
                  ))}
                </select>

                {selectedLanguageOption && (
                  <div className="ps-hosts-preview" aria-label="Registered podcast hosts">
                    {selectedLanguageOption.hosts.map((host) => (
                      <div key={host.role} className={`ps-host-chip ps-host-${host.role}`}>
                        <span className={`ps-host-dot ps-dot-${host.role}`} aria-hidden="true" />
                        <div>
                          <strong>{host.name}</strong>
                          <span>
                            {host.role === 'host_a' ? 'The Analyst' : 'The Curious Reader'}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}

                <button
                  type="button"
                  className="ps-primary-btn ps-full-btn"
                  onClick={() => void handleStartOrOpen()}
                  disabled={isAdvancing}
                >
                  {isAdvancing
                    ? 'Generating…'
                    : matchingExisting?.status === 'ready'
                      ? 'Open existing episode'
                      : matchingExisting
                        ? 'Resume episode'
                        : 'Generate episode'}
                </button>
              </section>

              {episodes.length > 0 && (
                <section className="ps-card" aria-label="Episode history">
                  <h2>Episodes</h2>
                  <ul className="ps-history-list">
                    {episodes.map((ep) => {
                      const lang = options.languages.find((l) => l.code === ep.language_code)
                      const isActive = activeEpisode?.episode_id === ep.episode_id
                      return (
                        <li key={ep.episode_id}>
                          <button
                            type="button"
                            className={`ps-history-item ${isActive ? 'is-active' : ''}`}
                            onClick={() => handleOpenHistoryEpisode(ep)}
                          >
                            <div className="ps-history-top">
                              <strong className="ps-history-preset">{ep.duration_preset}</strong>
                              <span className="ps-history-lang">
                                {lang?.native_name || ep.language_code}
                              </span>
                            </div>
                            <p className="ps-history-title">{ep.title || 'Untitled episode'}</p>
                            <div className="ps-history-meta">
                              <span className={`ps-status-pill ps-status-${ep.status}`}>
                                {ep.status === 'ready' && <IconCheck size={12} />}
                                {ep.status}
                              </span>
                              <span>
                                {ep.status === 'ready'
                                  ? formatDurationBadge(ep.duration_seconds)
                                  : ep.progress_total > 0
                                    ? `${ep.progress_current}/${ep.progress_total}`
                                    : 'Saved'}
                              </span>
                            </div>
                          </button>
                        </li>
                      )
                    })}
                  </ul>
                </section>
              )}
            </aside>

            {/* Right column: Generation Progress OR Player + Synced Transcript */}
            <section className="ps-stage">
              {actionError && (
                <div className="ps-alert" role="alert">
                  <IconAlert size={16} />
                  <span>{actionError}</span>
                </div>
              )}

              {activeEpisode && activeEpisode.status !== 'ready' && (
                <div className="ps-progress-card" role="status" aria-live="polite">
                  <div className="ps-progress-head">
                    <div>
                      <span className="ps-eyebrow">
                        {activeEpisode.duration_preset} · {activeEpisode.language_code}
                      </span>
                      <h2>{stageLabel(activeEpisode.status)}</h2>
                    </div>
                    {isAdvancing && <span className="spinner" aria-hidden="true" />}
                  </div>

                  {statusMessage && <p className="ps-progress-note">{statusMessage}</p>}

                  {activeEpisode.progress_total > 0 && (
                    <div className="ps-progress-bar-wrap">
                      <div className="ps-overall-track" aria-hidden="true">
                        <div
                          className="ps-overall-fill"
                          style={{ width: `${progressPct}%` }}
                        />
                      </div>
                      <span className="ps-time">
                        {activeEpisode.progress_current} / {activeEpisode.progress_total} segments
                      </span>
                    </div>
                  )}

                  <p className="ps-persistence-note">
                    Progress is saved to your library after each completed step. Keep this tab open
                    to continue advancing, or return anytime to resume where you left off.
                  </p>

                  {!isAdvancing && activeEpisode.needs_more_processing && (
                    <button
                      type="button"
                      className="ps-primary-btn"
                      onClick={() => void runBoundedLoop(activeEpisode)}
                    >
                      Resume generation
                    </button>
                  )}

                  {!isAdvancing && activeEpisode.status === 'failed' && (
                    <button
                      type="button"
                      className="ps-primary-btn"
                      onClick={() =>
                        void runBoundedLoop(activeEpisode, { retryFailed: true })
                      }
                    >
                      Retry from saved progress
                    </button>
                  )}
                </div>
              )}

              {loadingPlayback && (
                <div className="ps-center-card">
                  <span className="spinner" aria-hidden="true" />
                  <p>Loading episode audio…</p>
                </div>
              )}

              {playback && activeEpisode?.status === 'ready' && !loadingPlayback && (
                <PodcastPlayer
                  key={playback.episode_id}
                  playback={playback}
                  onRefreshPlayback={() => loadPlayback(playback.episode_id)}
                />
              )}

              {!activeEpisode && !loadingPlayback && (
                <div className="ps-center-card ps-empty-stage">
                  <IconHeadphones size={28} />
                  <h2>Ready when you are</h2>
                  <p>
                    Pick a duration and language to create a two-host conversation about the full
                    book, including its ending.
                  </p>
                </div>
              )}
            </section>
          </div>
        )}
      </main>
    </div>
  )
}
