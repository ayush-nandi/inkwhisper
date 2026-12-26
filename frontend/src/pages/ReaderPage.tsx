import ePub, {
  type Book as EpubBook,
  type NavItem,
  type Rendition,
} from 'epubjs'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import {
  ApiError,
  fetchBook,
  fetchBookFile,
  fetchReadingProgress,
  generateFullBookRecap,
  generateFullBookRecapAudio,
  generateRecap,
  generateRecapAudio,
  saveReadingProgress,
  type Book,
  type FullBookRecapResponse,
  type ReadingProgressUpdate,
  type RecapResponse,
} from '../services/books'
import './ReaderPage.css'

type ReaderTheme = 'light' | 'dark'
type SaveState = 'idle' | 'saving' | 'saved' | 'error'
type RecapMode = 'partial' | 'full'
type RecapState =
  | { status: 'idle' }
  | { status: 'saving_location' }
  | { status: 'generating' }
  | { status: 'ready'; data: RecapResponse }
  | { status: 'error'; message: string }
type FullBookRecapState =
  | { status: 'idle' }
  | { status: 'saving_location' }
  | { status: 'generating' }
  | { status: 'ready'; data: FullBookRecapResponse }
  | { status: 'error'; message: string }
type RecapAudioState =
  | { status: 'idle' }
  | { status: 'loading'; recapKey: string }
  | {
      status: 'ready'
      recapKey: string
      audioUrl: string
      isObjectUrl: boolean
      expiresAt: string | null
    }
  | { status: 'error'; recapKey: string; message: string }

const SIGNED_URL_EXPIRY_BUFFER_MS = 30_000

function isAudioUrlExpired(expiresAt: string | null): boolean {
  if (!expiresAt) {
    return false
  }
  const expiryMs = Date.parse(expiresAt)
  if (!Number.isFinite(expiryMs)) {
    return false
  }
  return Date.now() >= expiryMs - SIGNED_URL_EXPIRY_BUFFER_MS
}

const COMPLETION_THRESHOLD_PERCENT = 98

interface LoadedBookData {
  book: Book
  epubBuffer: ArrayBuffer
  initialCfi: string | null
  initialChapterHref: string | null
  initialProgressPercent: number
}

type LoadState =
  | { status: 'loading' }
  | { status: 'not_found'; message: string }
  | { status: 'error'; message: string }
  | { status: 'ready'; data: LoadedBookData }

const MIN_FONT_SIZE = 80
const MAX_FONT_SIZE = 180
const FONT_SIZE_STEP = 10
const SAVE_DEBOUNCE_MS = 600
const THEME_STORAGE_KEY = 'inkwhisper.reader.theme'
const FONT_SIZE_STORAGE_KEY = 'inkwhisper.reader.fontSize'

const READER_THEMES: Record<ReaderTheme, Record<string, Record<string, string>>> = {
  light: {
    body: {
      color: '#1d1b18',
      background: '#faf8f5',
      'line-height': '1.65',
    },
    'a, a:link, a:visited': {
      color: '#334e68',
    },
  },
  dark: {
    body: {
      color: '#e8e3da',
      background: '#161513',
      'line-height': '1.65',
    },
    'a, a:link, a:visited': {
      color: '#8fb3d4',
    },
  },
}

function readStoredTheme(): ReaderTheme {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY)
    return saved === 'dark' ? 'dark' : 'light'
  } catch {
    return 'light'
  }
}

function readStoredFontSize(): number {
  try {
    const raw = Number(localStorage.getItem(FONT_SIZE_STORAGE_KEY))
    if (Number.isFinite(raw) && raw >= MIN_FONT_SIZE && raw <= MAX_FONT_SIZE) {
      return raw
    }
  } catch {
    // Ignore storage read errors.
  }
  return 100
}

function clampPercent(value: number): number {
  if (!Number.isFinite(value)) {
    return 0
  }
  return Math.min(100, Math.max(0, Math.round(value * 100) / 100))
}

function normalizeHref(href: string): string {
  return href.split('#')[0].replace(/^\.\//, '').replace(/^\//, '').toLowerCase()
}

function findChapterLabel(items: NavItem[], chapterHref: string | null): string | null {
  if (!chapterHref) {
    return null
  }
  const target = normalizeHref(chapterHref)
  for (const item of items) {
    if (normalizeHref(item.href) === target || target.endsWith(normalizeHref(item.href))) {
      return item.label.trim()
    }
    if (item.subitems && item.subitems.length > 0) {
      const nested = findChapterLabel(item.subitems, chapterHref)
      if (nested) {
        return nested
      }
    }
  }
  return null
}

interface TocListProps {
  items: NavItem[]
  activeHref: string | null
  onSelect: (href: string) => void
  depth?: number
}

function TocList({ items, activeHref, onSelect, depth = 0 }: TocListProps) {
  const normalizedActive = activeHref ? normalizeHref(activeHref) : null

  return (
    <ul className={depth === 0 ? 'toc-list' : 'toc-sublist'}>
      {items.map((item) => {
        const normalizedItem = normalizeHref(item.href)
        const isActive =
          normalizedActive !== null &&
          (normalizedActive === normalizedItem ||
            normalizedActive.endsWith(normalizedItem))

        return (
          <li key={`${item.id}-${item.href}`}>
            <button
              type="button"
              className={`toc-item ${isActive ? 'toc-item-active' : ''}`}
              onClick={() => onSelect(item.href)}
            >
              {item.label.trim()}
            </button>
            {item.subitems && item.subitems.length > 0 && (
              <TocList
                items={item.subitems}
                activeHref={activeHref}
                onSelect={onSelect}
                depth={depth + 1}
              />
            )}
          </li>
        )
      })}
    </ul>
  )
}

export function ReaderPage() {
  const { bookId } = useParams<{ bookId: string }>()
  const viewerRef = useRef<HTMLDivElement | null>(null)
  const epubBookRef = useRef<EpubBook | null>(null)
  const renditionRef = useRef<Rendition | null>(null)
  const locationsReadyRef = useRef(false)
  const currentCfiRef = useRef<string | null>(null)
  const currentChapterRef = useRef<string | null>(null)
  const currentPercentRef = useRef<number>(0)
  const suppressSaveRef = useRef(false)
  const saveTimerRef = useRef<number | null>(null)
  const pendingPayloadRef = useRef<ReadingProgressUpdate | null>(null)
  const saveSeqRef = useRef(0)
  const mountedRef = useRef(true)

  const [loadAttempt, setLoadAttempt] = useState(0)
  const [loadState, setLoadState] = useState<LoadState>({ status: 'loading' })
  const [tocItems, setTocItems] = useState<NavItem[]>([])
  const [tocOpen, setTocOpen] = useState(false)
  const [theme, setTheme] = useState<ReaderTheme>(readStoredTheme)
  const [fontSize, setFontSize] = useState<number>(readStoredFontSize)
  const [progressPercent, setProgressPercent] = useState<number>(0)
  const [chapterHref, setChapterHref] = useState<string | null>(null)
  const [currentCfi, setCurrentCfi] = useState<string | null>(null)
  const [isBookAtEnd, setIsBookAtEnd] = useState(false)
  const [saveState, setSaveState] = useState<SaveState>('idle')
  const [isReadyToRead, setIsReadyToRead] = useState(false)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [recapOpen, setRecapOpen] = useState(false)
  const [recapMode, setRecapMode] = useState<RecapMode>('partial')
  const [recapState, setRecapState] = useState<RecapState>({ status: 'idle' })
  const [fullRecapState, setFullRecapState] = useState<FullBookRecapState>({
    status: 'idle',
  })
  const [recapAudioState, setRecapAudioState] = useState<RecapAudioState>({
    status: 'idle',
  })
  const recapAbortRef = useRef<AbortController | null>(null)
  const audioAbortRef = useRef<AbortController | null>(null)
  const audioObjectUrlRef = useRef<string | null>(null)
  const audioElementRef = useRef<HTMLAudioElement | null>(null)
  const currentRecapCfiRef = useRef<string | null>(null)
  const refreshedSignedUrlKeyRef = useRef<string | null>(null)

  const invalidateRecapAudio = useCallback(() => {
    audioAbortRef.current?.abort()
    audioAbortRef.current = null
    if (audioObjectUrlRef.current) {
      URL.revokeObjectURL(audioObjectUrlRef.current)
      audioObjectUrlRef.current = null
    }
    setRecapAudioState((previous) =>
      previous.status === 'idle' ? previous : { status: 'idle' },
    )
  }, [])

  const themeRef = useRef<ReaderTheme>(theme)
  const fontSizeRef = useRef<number>(fontSize)
  useEffect(() => {
    themeRef.current = theme
  }, [theme])
  useEffect(() => {
    fontSizeRef.current = fontSize
  }, [fontSize])

  const flushPendingSave = useCallback(
    (keepalive = false) => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      const pending = pendingPayloadRef.current
      if (!pending || !bookId) {
        return
      }
      pendingPayloadRef.current = null

      if (!keepalive && mountedRef.current) {
        setSaveState('saving')
      }

      const seq = ++saveSeqRef.current
      console.debug('[InkWhisper:progress] save:start', {
        seq,
        bookId,
        cfi: pending.cfi,
        chapterHref: pending.chapter_href,
        progressPercent: pending.progress_percent,
        keepalive,
      })

      saveReadingProgress(bookId, pending, keepalive)
        .then((saved) => {
          console.debug('[InkWhisper:progress] save:ok', {
            seq,
            bookId,
            cfi: saved.cfi,
            progressPercent: saved.progress_percent,
            updatedAt: saved.updated_at,
          })
          if (!keepalive && mountedRef.current) {
            setSaveState('saved')
          }
        })
        .catch((error: unknown) => {
          console.debug('[InkWhisper:progress] save:error', {
            seq,
            bookId,
            error: error instanceof Error ? error.name : 'unknown',
          })
          if (!keepalive && mountedRef.current) {
            setSaveState('error')
          }
        })
    },
    [bookId],
  )

  const scheduleSave = useCallback(
    (payload: ReadingProgressUpdate) => {
      pendingPayloadRef.current = payload
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
      }
      saveTimerRef.current = window.setTimeout(() => {
        flushPendingSave(false)
      }, SAVE_DEBOUNCE_MS)
    },
    [flushPendingSave],
  )

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      flushPendingSave(true)
    }
  }, [flushPendingSave])

  // Load book metadata, saved progress, and EPUB bytes from the backend.
  useEffect(() => {
    if (!bookId) {
      return
    }
    const controller = new AbortController()
    let active = true

    Promise.all([
      fetchBook(bookId, controller.signal),
      fetchReadingProgress(bookId, controller.signal),
      fetchBookFile(bookId, controller.signal),
    ])
      .then(([book, progress, epubBuffer]) => {
        if (!active) {
          return
        }
        const initialCfi = progress.has_progress ? progress.cfi : null
        const initialChapterHref = progress.has_progress
          ? progress.chapter_href
          : null
        const initialProgressPercent = progress.has_progress
          ? clampPercent(progress.progress_percent)
          : 0

        console.debug('[InkWhisper:progress] load:ok', {
          bookId,
          hasProgress: progress.has_progress,
          initialCfi,
          initialChapterHref,
          initialProgressPercent,
          updatedAt: progress.updated_at,
        })

        currentCfiRef.current = initialCfi
        currentChapterRef.current = initialChapterHref
        currentPercentRef.current = initialProgressPercent

        setCurrentCfi(initialCfi)
        setProgressPercent(initialProgressPercent)
        setChapterHref(initialChapterHref)
        setIsBookAtEnd(initialProgressPercent >= COMPLETION_THRESHOLD_PERCENT)
        setSaveState(progress.has_progress ? 'saved' : 'idle')
        setLoadState({
          status: 'ready',
          data: {
            book,
            epubBuffer,
            initialCfi,
            initialChapterHref,
            initialProgressPercent,
          },
        })
      })
      .catch((error: unknown) => {
        if (
          !active ||
          (error instanceof DOMException && error.name === 'AbortError')
        ) {
          return
        }
        if (error instanceof ApiError && error.status === 404) {
          setLoadState({
            status: 'not_found',
            message: error.message || 'This book could not be found.',
          })
          return
        }
        setLoadState({
          status: 'error',
          message:
            error instanceof Error
              ? error.message
              : 'Failed to load the book.',
        })
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [bookId, loadAttempt])

  // Initialize EPUB.js once data is loaded and the viewer element is mounted.
  useEffect(() => {
    if (loadState.status !== 'ready' || !viewerRef.current) {
      return
    }

    const container = viewerRef.current
    const { epubBuffer, initialCfi, book: loadedBook } = loadState.data
    const activeBookId = loadedBook.id
    let cancelled = false

    const epubBook = ePub(epubBuffer.slice(0))
    epubBookRef.current = epubBook
    locationsReadyRef.current = false

    const rendition = epubBook.renderTo(container, {
      width: '100%',
      height: '100%',
      flow: 'paginated',
      spread: 'auto',
    })
    renditionRef.current = rendition

    rendition.themes.register('light', READER_THEMES.light)
    rendition.themes.register('dark', READER_THEMES.dark)
    rendition.themes.select(themeRef.current)
    rendition.themes.fontSize(`${fontSizeRef.current}%`)

    let initialRelocationSeen = false

    const handleRelocated = (location: {
      atEnd?: boolean
      start?: { cfi?: string; href?: string; percentage?: number }
    }) => {
      if (cancelled) {
        return
      }
      const cfi = location.start?.cfi
      if (!cfi) {
        return
      }

      const nextChapter = location.start?.href ?? null
      let nextPercent = currentPercentRef.current

      if (locationsReadyRef.current) {
        const computed = epubBook.locations.percentageFromCfi(cfi)
        nextPercent = clampPercent(computed * 100)
      } else if (typeof location.start?.percentage === 'number') {
        nextPercent = clampPercent(location.start.percentage * 100)
      }

      const reachedEnd = Boolean(location.atEnd)
      if (reachedEnd) {
        nextPercent = 100
      }

      const willSave = initialRelocationSeen && !suppressSaveRef.current
      console.debug('[InkWhisper:progress] relocated', {
        bookId: activeBookId,
        cfi,
        chapterHref: nextChapter,
        nextPercent,
        rawStartPercentage: location.start?.percentage ?? null,
        locationsReady: locationsReadyRef.current,
        atEnd: reachedEnd,
        initialRelocationSeen,
        suppressSave: suppressSaveRef.current,
        willSave,
      })

      currentCfiRef.current = cfi
      currentChapterRef.current = nextChapter
      currentPercentRef.current = nextPercent

      setCurrentCfi(cfi)
      setChapterHref(nextChapter)
      setProgressPercent(nextPercent)
      if (reachedEnd || nextPercent >= COMPLETION_THRESHOLD_PERCENT) {
        setIsBookAtEnd(true)
      }

      if (currentRecapCfiRef.current && currentRecapCfiRef.current !== cfi) {
        invalidateRecapAudio()
      }

      if (!initialRelocationSeen) {
        initialRelocationSeen = true
        return
      }

      if (suppressSaveRef.current) {
        suppressSaveRef.current = false
        return
      }

      scheduleSave({
        cfi,
        chapter_href: nextChapter,
        progress_percent: nextPercent,
      })
    }

    const handleKeyUp = (event: KeyboardEvent) => {
      if (event.key === 'ArrowLeft') {
        void rendition.prev()
      } else if (event.key === 'ArrowRight') {
        void rendition.next()
      }
    }

    rendition.on('relocated', handleRelocated)
    rendition.on('keyup', handleKeyUp)

    epubBook.loaded.navigation
      .then((navigation) => {
        if (!cancelled) {
          setTocItems(navigation.toc ?? [])
        }
      })
      .catch(() => {
        // Non-fatal: some EPUBs have empty or malformed navigation.
      })

    const displayPromise = initialCfi
      ? rendition.display(initialCfi).catch((error: unknown) => {
          console.debug('[InkWhisper:progress] display:fallback', {
            bookId: activeBookId,
            initialCfi,
            error: error instanceof Error ? error.message : 'unknown',
          })
          return rendition.display()
        })
      : rendition.display()

    displayPromise
      .then(() => {
        if (cancelled) {
          return
        }
        setIsReadyToRead(true)
        return epubBook.locations.generate(1024).then(() => {
          if (cancelled || !currentCfiRef.current) {
            return
          }
          locationsReadyRef.current = true
          const previousPercent = currentPercentRef.current
          const accuratePercent = clampPercent(
            epubBook.locations.percentageFromCfi(currentCfiRef.current) * 100,
          )
          console.debug('[InkWhisper:progress] locations:ready', {
            bookId: activeBookId,
            cfi: currentCfiRef.current,
            previousPercent,
            accuratePercent,
            totalLocations: epubBook.locations.length(),
          })
          currentPercentRef.current = accuratePercent
          setProgressPercent(accuratePercent)
        })
      })
      .catch(() => {
        if (!cancelled) {
          setRenderError('Could not render this EPUB file.')
        }
      })

    return () => {
      cancelled = true
      rendition.off('relocated', handleRelocated)
      rendition.off('keyup', handleKeyUp)
      epubBook.destroy()
      epubBookRef.current = null
      renditionRef.current = null
      locationsReadyRef.current = false
    }
  }, [loadState, scheduleSave, invalidateRecapAudio])

  // Apply theme changes while preserving the exact current EPUB CFI location.
  useEffect(() => {
    const rendition = renditionRef.current
    if (!rendition) {
      return
    }
    const anchorCfi = currentCfiRef.current
    rendition.themes.select(theme)
    if (anchorCfi) {
      suppressSaveRef.current = true
      void rendition.display(anchorCfi).finally(() => {
        suppressSaveRef.current = false
      })
    }
  }, [theme])

  // Apply font-size changes while preserving the exact current EPUB CFI location.
  useEffect(() => {
    const rendition = renditionRef.current
    if (!rendition) {
      return
    }
    const anchorCfi = currentCfiRef.current
    rendition.themes.fontSize(`${fontSize}%`)
    if (anchorCfi) {
      suppressSaveRef.current = true
      void rendition.display(anchorCfi).finally(() => {
        suppressSaveRef.current = false
      })
    }
  }, [fontSize])

  // Support left/right arrow keys when focus is outside the EPUB iframe.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (loadState.status !== 'ready' || !renditionRef.current) {
        return
      }
      const target = event.target as HTMLElement | null
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.isContentEditable)
      ) {
        return
      }
      if (event.key === 'ArrowLeft') {
        event.preventDefault()
        void renditionRef.current.prev()
      } else if (event.key === 'ArrowRight') {
        event.preventDefault()
        void renditionRef.current.next()
      } else if (event.key === 'Escape') {
        if (recapOpen) {
          recapAbortRef.current?.abort()
          recapAbortRef.current = null
          setRecapOpen(false)
        } else if (tocOpen) {
          setTocOpen(false)
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [loadState.status, tocOpen, recapOpen])

  useEffect(() => {
    return () => {
      recapAbortRef.current?.abort()
      audioAbortRef.current?.abort()
      if (audioObjectUrlRef.current) {
        URL.revokeObjectURL(audioObjectUrlRef.current)
        audioObjectUrlRef.current = null
      }
    }
  }, [])

  const handleToggleTheme = () => {
    setTheme((previous) => {
      const next: ReaderTheme = previous === 'light' ? 'dark' : 'light'
      try {
        localStorage.setItem(THEME_STORAGE_KEY, next)
      } catch {
        // Ignore storage errors.
      }
      return next
    })
  }

  const handleFontSizeChange = (delta: number) => {
    setFontSize((previous) => {
      const next = Math.min(
        MAX_FONT_SIZE,
        Math.max(MIN_FONT_SIZE, previous + delta),
      )
      try {
        localStorage.setItem(FONT_SIZE_STORAGE_KEY, String(next))
      } catch {
        // Ignore storage errors.
      }
      return next
    })
  }

  const handlePrevPage = () => {
    void renditionRef.current?.prev()
  }

  const handleNextPage = () => {
    void renditionRef.current?.next()
  }

  const handleSelectChapter = (href: string) => {
    void renditionRef.current?.display(href)
    if (window.innerWidth < 900) {
      setTocOpen(false)
    }
  }

  const handleRetryLoad = () => {
    setIsReadyToRead(false)
    setRenderError(null)
    setLoadState({ status: 'loading' })
    setLoadAttempt((previous) => previous + 1)
  }

  const handleCloseRecap = () => {
    recapAbortRef.current?.abort()
    recapAbortRef.current = null
    setRecapOpen(false)
  }

  const handleRequestRecap = async () => {
    if (!bookId) {
      return
    }
    recapAbortRef.current?.abort()
    const controller = new AbortController()
    recapAbortRef.current = controller

    invalidateRecapAudio()
    currentRecapCfiRef.current = null
    setRecapMode('partial')
    setRecapOpen(true)

    const cfi = currentCfiRef.current
    if (!cfi) {
      setRecapState({
        status: 'error',
        message: 'Reading position is not ready yet. Please open a page first.',
      })
      return
    }

    // Cancel any debounced save and persist the latest position before requesting recap.
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    pendingPayloadRef.current = null

    setRecapState({ status: 'saving_location' })
    setSaveState('saving')

    try {
      await saveReadingProgress(bookId, {
        cfi,
        chapter_href: currentChapterRef.current,
        progress_percent: currentPercentRef.current,
      })
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setSaveState('saved')
    } catch (error: unknown) {
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setSaveState('error')
      const message =
        error instanceof Error
          ? error.message
          : 'Could not save your reading position.'
      setRecapState({
        status: 'error',
        message: `Unable to save your current reading position before recap: ${message}`,
      })
      return
    }

    setRecapState({ status: 'generating' })
    try {
      const data = await generateRecap(bookId, controller.signal)
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      currentRecapCfiRef.current = data.cfi
      setRecapState({ status: 'ready', data })
    } catch (error: unknown) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        return
      }
      setRecapState({
        status: 'error',
        message:
          error instanceof Error
            ? error.message
            : 'Failed to generate recap.',
      })
    } finally {
      if (recapAbortRef.current === controller) {
        recapAbortRef.current = null
      }
    }
  }

  const handleRequestFullBookRecap = async () => {
    if (!bookId) {
      return
    }
    recapAbortRef.current?.abort()
    const controller = new AbortController()
    recapAbortRef.current = controller

    setRecapMode('full')
    setRecapOpen(true)

    const cfi = currentCfiRef.current
    if (!cfi) {
      setFullRecapState({
        status: 'error',
        message: 'Reading position is not ready yet. Please open the final page first.',
      })
      return
    }

    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    pendingPayloadRef.current = null

    setFullRecapState({ status: 'saving_location' })
    setSaveState('saving')

    try {
      await saveReadingProgress(bookId, {
        cfi,
        chapter_href: currentChapterRef.current,
        progress_percent: currentPercentRef.current,
      })
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setSaveState('saved')
    } catch (error: unknown) {
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setSaveState('error')
      const message =
        error instanceof Error
          ? error.message
          : 'Could not save your reading position.'
      setFullRecapState({
        status: 'error',
        message: `Unable to save your reading position: ${message}`,
      })
      return
    }

    setFullRecapState({ status: 'generating' })
    try {
      const data = await generateFullBookRecap(bookId, controller.signal)
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setFullRecapState({ status: 'ready', data })
    } catch (error: unknown) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        return
      }
      setFullRecapState({
        status: 'error',
        message:
          error instanceof Error
            ? error.message
            : 'Failed to generate full-book recap.',
      })
    } finally {
      if (recapAbortRef.current === controller) {
        recapAbortRef.current = null
      }
    }
  }

  const handleListenToText = async (
    recapKey: string,
    text: string,
    cfiForRequest: string,
  ) => {
    if (!bookId) {
      return
    }

    if (recapAudioState.status === 'loading' && recapAudioState.recapKey === recapKey) {
      return
    }

    if (recapAudioState.status === 'ready' && recapAudioState.recapKey === recapKey) {
      const player = audioElementRef.current
      if (player) {
        player.currentTime = 0
        void player.play().catch(() => {
          // Ignore autoplay restrictions; user can press play in controls.
        })
      }
      return
    }

    invalidateRecapAudio()
    const controller = new AbortController()
    audioAbortRef.current = controller
    setRecapAudioState({ status: 'loading', recapKey })

    try {
      const blob = await generateRecapAudio(
        bookId,
        { text, cfi: cfiForRequest },
        controller.signal,
      )
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      const objectUrl = URL.createObjectURL(blob)
      if (audioObjectUrlRef.current) {
        URL.revokeObjectURL(audioObjectUrlRef.current)
      }
      audioObjectUrlRef.current = objectUrl
      setRecapAudioState({
        status: 'ready',
        recapKey,
        audioUrl: objectUrl,
        isObjectUrl: true,
        expiresAt: null,
      })
    } catch (error: unknown) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        return
      }
      setRecapAudioState({
        status: 'error',
        recapKey,
        message:
          error instanceof Error
            ? error.message
            : 'Failed to generate voice recap.',
      })
    } finally {
      if (audioAbortRef.current === controller) {
        audioAbortRef.current = null
      }
    }
  }

  const handleListenToRecap = (data: RecapResponse) => {
    const recapKey = `partial:${bookId}:${data.cfi}:${data.generated_at}`
    return handleListenToText(recapKey, data.recap, data.cfi)
  }

  const handleListenToFullRecap = async (
    data: FullBookRecapResponse,
    forceRefresh = false,
  ) => {
    if (!bookId) {
      return
    }
    const cfi = currentCfiRef.current
    if (!cfi) {
      return
    }
    const recapKey = `full:${bookId}:${data.generated_at}`

    if (
      recapAudioState.status === 'loading' &&
      recapAudioState.recapKey === recapKey
    ) {
      return
    }

    if (
      !forceRefresh &&
      recapAudioState.status === 'ready' &&
      recapAudioState.recapKey === recapKey &&
      !isAudioUrlExpired(recapAudioState.expiresAt)
    ) {
      const player = audioElementRef.current
      if (player) {
        player.currentTime = 0
        void player.play().catch(() => {
          // Ignore autoplay restrictions; user can press play in controls.
        })
      }
      return
    }

    invalidateRecapAudio()
    if (!forceRefresh) {
      refreshedSignedUrlKeyRef.current = null
    }

    const controller = new AbortController()
    audioAbortRef.current = controller
    setRecapAudioState({ status: 'loading', recapKey })

    try {
      const result = await generateFullBookRecapAudio(
        bookId,
        { text: data.narration_text, cfi },
        controller.signal,
      )
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      setRecapAudioState({
        status: 'ready',
        recapKey,
        audioUrl: result.audio_url,
        isObjectUrl: false,
        expiresAt: result.expires_at,
      })
    } catch (error: unknown) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        return
      }
      setRecapAudioState({
        status: 'error',
        recapKey,
        message:
          error instanceof Error
            ? error.message
            : 'Failed to load full-book voice recap.',
      })
    } finally {
      if (audioAbortRef.current === controller) {
        audioAbortRef.current = null
      }
    }
  }

  const handleFullAudioPlaybackError = (data: FullBookRecapResponse) => {
    const recapKey = `full:${bookId}:${data.generated_at}`
    // Automatically request one fresh signed URL in case the previous link expired.
    if (refreshedSignedUrlKeyRef.current !== recapKey) {
      refreshedSignedUrlKeyRef.current = recapKey
      void handleListenToFullRecap(data, true)
      return
    }
    invalidateRecapAudio()
    setRecapAudioState({
      status: 'error',
      recapKey,
      message: 'Audio playback failed or the playback link expired. Please retry.',
    })
  }

  const isRecapBusy =
    recapState.status === 'saving_location' ||
    recapState.status === 'generating'
  const isFullRecapBusy =
    fullRecapState.status === 'saving_location' ||
    fullRecapState.status === 'generating'
  const isBookCompleted =
    isBookAtEnd || progressPercent >= COMPLETION_THRESHOLD_PERCENT

  const currentChapterLabel = findChapterLabel(tocItems, chapterHref)

  if (!bookId) {
    return (
      <div className={`reader-shell reader-theme-${theme}`}>
        <div className="reader-state">
          <h1>Missing book ID</h1>
          <p>Choose a book from your library to start reading.</p>
          <Link to="/" className="reader-action-link">
            Back to Library
          </Link>
        </div>
      </div>
    )
  }

  if (loadState.status === 'loading') {
    return (
      <div className={`reader-shell reader-theme-${theme}`}>
        <header className="reader-toolbar">
          <Link to="/" className="reader-back-link">
            ← Library
          </Link>
        </header>
        <div className="reader-state" aria-live="polite">
          <h1>Opening book…</h1>
          <p>Loading your EPUB and saved reading position.</p>
        </div>
      </div>
    )
  }

  if (loadState.status === 'not_found') {
    return (
      <div className={`reader-shell reader-theme-${theme}`}>
        <header className="reader-toolbar">
          <Link to="/" className="reader-back-link">
            ← Library
          </Link>
        </header>
        <div className="reader-state" role="alert">
          <h1>Book not found</h1>
          <p>{loadState.message}</p>
          <Link to="/" className="reader-action-link">
            Back to Library
          </Link>
        </div>
      </div>
    )
  }

  if (loadState.status === 'error') {
    return (
      <div className={`reader-shell reader-theme-${theme}`}>
        <header className="reader-toolbar">
          <Link to="/" className="reader-back-link">
            ← Library
          </Link>
        </header>
        <div className="reader-state" role="alert">
          <h1>Could not open book</h1>
          <p>{loadState.message}</p>
          <div className="reader-state-actions">
            <button
              type="button"
              className="reader-btn reader-btn-primary"
              onClick={handleRetryLoad}
            >
              Retry
            </button>
            <Link to="/" className="reader-action-link">
              Back to Library
            </Link>
          </div>
        </div>
      </div>
    )
  }

  const { book } = loadState.data

  return (
    <div className={`reader-shell reader-theme-${theme}`}>
      <header className="reader-toolbar">
        <div className="reader-toolbar-left">
          <Link
            to="/"
            className="reader-back-link"
            onClick={() => flushPendingSave(true)}
          >
            ← Library
          </Link>
          <button
            type="button"
            className="reader-btn"
            onClick={() => setTocOpen((open) => !open)}
            aria-expanded={tocOpen}
            aria-controls="reader-toc-drawer"
          >
            Contents
          </button>
        </div>

        <div className="reader-book-meta">
          <h1 className="reader-book-title" title={book.title}>
            {book.title}
          </h1>
          {book.author && (
            <span className="reader-book-author" title={book.author}>
              {book.author}
            </span>
          )}
        </div>

        <div className="reader-toolbar-right">
          <div className="font-controls" aria-label="Font size controls">
            <button
              type="button"
              className="reader-btn reader-btn-compact"
              onClick={() => handleFontSizeChange(-FONT_SIZE_STEP)}
              disabled={fontSize <= MIN_FONT_SIZE}
              aria-label="Decrease font size"
            >
              A−
            </button>
            <span className="font-size-value" aria-live="polite">
              {fontSize}%
            </span>
            <button
              type="button"
              className="reader-btn reader-btn-compact"
              onClick={() => handleFontSizeChange(FONT_SIZE_STEP)}
              disabled={fontSize >= MAX_FONT_SIZE}
              aria-label="Increase font size"
            >
              A+
            </button>
          </div>

          <button
            type="button"
            className="reader-btn reader-btn-primary"
            onClick={() => void handleRequestRecap()}
            disabled={!isReadyToRead || isRecapBusy || isFullRecapBusy}
          >
            {isRecapBusy ? 'Recapping…' : 'Recap so far'}
          </button>

          {isBookCompleted && (
            <button
              type="button"
              className="reader-btn reader-btn-complete"
              onClick={() => void handleRequestFullBookRecap()}
              disabled={!isReadyToRead || isRecapBusy || isFullRecapBusy}
            >
              {isFullRecapBusy ? 'Generating…' : 'Full Book Recap'}
            </button>
          )}

          <button
            type="button"
            className="reader-btn"
            onClick={handleToggleTheme}
            aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`}
          >
            {theme === 'light' ? 'Dark' : 'Light'}
          </button>
        </div>
      </header>

      <div className="reader-body">
        {tocOpen && (
          <aside
            id="reader-toc-drawer"
            className="toc-drawer"
            aria-label="Table of contents"
          >
            <div className="toc-header">
              <h2>Contents</h2>
              <button
                type="button"
                className="toc-close"
                onClick={() => setTocOpen(false)}
                aria-label="Close table of contents"
              >
                ×
              </button>
            </div>
            {tocItems.length > 0 ? (
              <TocList
                items={tocItems}
                activeHref={chapterHref}
                onSelect={handleSelectChapter}
              />
            ) : (
              <p className="toc-empty">No table of contents available.</p>
            )}
          </aside>
        )}

        <main className="reader-stage">
          <button
            type="button"
            className="nav-arrow nav-prev"
            onClick={handlePrevPage}
            disabled={!isReadyToRead}
            aria-label="Previous page"
          >
            ‹
          </button>

          <div className="reader-viewport-wrapper">
            {renderError && (
              <div className="reader-render-error" role="alert">
                {renderError}
              </div>
            )}
            <div
              ref={viewerRef}
              className="reader-viewport"
              aria-label={`Reading ${book.title}`}
            />
          </div>

          <button
            type="button"
            className="nav-arrow nav-next"
            onClick={handleNextPage}
            disabled={!isReadyToRead}
            aria-label="Next page"
          >
            ›
          </button>
        </main>

        {recapOpen && (
          <aside
            className="recap-drawer"
            aria-label={recapMode === 'full' ? 'Full Book Recap' : 'Recap so far'}
            aria-live="polite"
          >
            <div className="toc-header">
              <h2>
                {recapMode === 'full' ? 'Full Book Recap' : 'Recap so far'}
              </h2>
              <button
                type="button"
                className="toc-close"
                onClick={handleCloseRecap}
                aria-label="Close recap panel"
              >
                ×
              </button>
            </div>

            <div className="recap-content">
              {recapMode === 'full' ? (
                <>
                  {fullRecapState.status === 'saving_location' && (
                    <p className="recap-status">
                      Confirming completion status…
                    </p>
                  )}

                  {fullRecapState.status === 'generating' && (
                    <p className="recap-status">
                      Summarizing the complete book across all chapters…
                    </p>
                  )}

                  {fullRecapState.status === 'error' && (
                    <div className="recap-error" role="alert">
                      <p>{fullRecapState.message}</p>
                      <button
                        type="button"
                        className="reader-btn reader-btn-primary"
                        onClick={() => void handleRequestFullBookRecap()}
                        disabled={!isReadyToRead}
                      >
                        Retry
                      </button>
                    </div>
                  )}

                  {fullRecapState.status === 'ready' && (() => {
                    const fullRecap = fullRecapState.data
                    const fullRecapKey = `full:${bookId}:${fullRecap.generated_at}`
                    const isAudioLoading =
                      recapAudioState.status === 'loading' &&
                      recapAudioState.recapKey === fullRecapKey
                    const hasReadyAudio =
                      recapAudioState.status === 'ready' &&
                      recapAudioState.recapKey === fullRecapKey
                    const audioError =
                      recapAudioState.status === 'error' &&
                      recapAudioState.recapKey === fullRecapKey
                        ? recapAudioState.message
                        : null

                    return (
                      <>
                        <p className="recap-meta">
                          Complete book ·{' '}
                          <strong>{fullRecap.chapters_included}</strong>{' '}
                          {fullRecap.chapters_included === 1
                            ? 'chapter'
                            : 'chapters'}
                          {fullRecap.chunk_count > 1
                            ? ` · ${fullRecap.chunk_count} sections`
                            : ''}
                          {fullRecap.cached ? ' · Cached' : ''}
                        </p>

                        <div className="recap-audio-section">
                          <button
                            type="button"
                            className="reader-btn recap-listen-btn"
                            onClick={() => void handleListenToFullRecap(fullRecap)}
                            disabled={isAudioLoading || !currentCfi}
                          >
                            {isAudioLoading
                              ? 'Generating audio…'
                              : hasReadyAudio
                                ? 'Replay full recap'
                                : 'Listen to full recap'}
                          </button>

                          {audioError && (
                            <div className="recap-audio-error" role="alert">
                              <p>{audioError}</p>
                              <button
                                type="button"
                                className="reader-btn"
                                onClick={() =>
                                  void handleListenToFullRecap(fullRecap)
                                }
                                disabled={isAudioLoading}
                              >
                                Retry audio
                              </button>
                            </div>
                          )}

                          {hasReadyAudio && (
                            <audio
                              ref={audioElementRef}
                              className="recap-audio-player"
                              controls
                              preload="metadata"
                              src={recapAudioState.audioUrl}
                              onError={() => handleFullAudioPlaybackError(fullRecap)}
                              aria-label="Full book voice recap player"
                            />
                          )}
                        </div>

                        <div className="full-recap-sections">
                          {fullRecap.overall_story && (
                            <section className="full-recap-section">
                              <h3>Overall Story</h3>
                              <p>{fullRecap.overall_story}</p>
                            </section>
                          )}

                          {fullRecap.major_events.length > 0 && (
                            <section className="full-recap-section">
                              <h3>Major Events</h3>
                              <ul>
                                {fullRecap.major_events.map((event, idx) => (
                                  <li key={idx}>{event}</li>
                                ))}
                              </ul>
                            </section>
                          )}

                          {fullRecap.character_development && (
                            <section className="full-recap-section">
                              <h3>Character Development</h3>
                              <p>{fullRecap.character_development}</p>
                            </section>
                          )}

                          {fullRecap.themes.length > 0 && (
                            <section className="full-recap-section">
                              <h3>Themes</h3>
                              <ul className="theme-list">
                                {fullRecap.themes.map((themeItem, idx) => (
                                  <li key={idx} className="theme-chip">
                                    {themeItem}
                                  </li>
                                ))}
                              </ul>
                            </section>
                          )}

                          {fullRecap.ending && (
                            <section className="full-recap-section">
                              <h3>Ending</h3>
                              <p>{fullRecap.ending}</p>
                            </section>
                          )}
                        </div>
                      </>
                    )
                  })()}
                </>
              ) : (
                <>
                  {recapState.status === 'saving_location' && (
                    <p className="recap-status">
                      Saving your current reading position…
                    </p>
                  )}

                  {recapState.status === 'generating' && (
                    <p className="recap-status">
                      Generating a spoiler-free recap up to your current page…
                    </p>
                  )}

                  {recapState.status === 'error' && (
                    <div className="recap-error" role="alert">
                      <p>{recapState.message}</p>
                      <button
                        type="button"
                        className="reader-btn reader-btn-primary"
                        onClick={() => void handleRequestRecap()}
                        disabled={!isReadyToRead}
                      >
                        Retry
                      </button>
                    </div>
                  )}

                  {recapState.status === 'ready' && (() => {
                    const activeRecap = recapState.data
                    const activeRecapKey = `partial:${bookId}:${activeRecap.cfi}:${activeRecap.generated_at}`
                    const isAudioLoading =
                      recapAudioState.status === 'loading' &&
                      recapAudioState.recapKey === activeRecapKey
                    const hasReadyAudio =
                      recapAudioState.status === 'ready' &&
                      recapAudioState.recapKey === activeRecapKey
                    const audioError =
                      recapAudioState.status === 'error' &&
                      recapAudioState.recapKey === activeRecapKey
                        ? recapAudioState.message
                        : null
                    const positionChanged =
                      currentCfi !== null && currentCfi !== activeRecap.cfi

                    return (
                      <>
                        <p className="recap-meta">
                          Covers through{' '}
                          <strong>
                            {Math.round(activeRecap.progress_percent)}%
                          </strong>
                          {findChapterLabel(tocItems, activeRecap.chapter_href)
                            ? ` · ${findChapterLabel(tocItems, activeRecap.chapter_href)}`
                            : ''}
                          {activeRecap.chunk_count > 1
                            ? ` · ${activeRecap.chunk_count} sections`
                            : ''}
                        </p>

                        <div className="recap-audio-section">
                          {positionChanged ? (
                            <p className="recap-audio-stale">
                              Reading position changed. Generate a fresh recap
                              for updated audio.
                            </p>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="reader-btn recap-listen-btn"
                                onClick={() =>
                                  void handleListenToRecap(activeRecap)
                                }
                                disabled={isAudioLoading}
                              >
                                {isAudioLoading
                                  ? 'Generating audio…'
                                  : hasReadyAudio
                                    ? 'Replay recap'
                                    : 'Listen to recap'}
                              </button>

                              {audioError && (
                                <div className="recap-audio-error" role="alert">
                                  <p>{audioError}</p>
                                  <button
                                    type="button"
                                    className="reader-btn"
                                    onClick={() =>
                                      void handleListenToRecap(activeRecap)
                                    }
                                    disabled={isAudioLoading}
                                  >
                                    Retry audio
                                  </button>
                                </div>
                              )}

                              {hasReadyAudio && (
                                <audio
                                  ref={audioElementRef}
                                  className="recap-audio-player"
                                  controls
                                  src={recapAudioState.audioUrl}
                                  aria-label="Voice recap player"
                                />
                              )}
                            </>
                          )}
                        </div>

                        <div className="recap-paragraphs">
                          {activeRecap.recap
                            .split(/\n{2,}/)
                            .map((paragraph) => paragraph.trim())
                            .filter(Boolean)
                            .map((paragraph, index) => (
                              <p key={index}>{paragraph}</p>
                            ))}
                        </div>
                      </>
                    )
                  })()}
                </>
              )}
            </div>
          </aside>
        )}
      </div>

      <footer className="reader-footer">
        <div className="footer-chapter" title={currentChapterLabel ?? ''}>
          {currentChapterLabel ?? (isReadyToRead ? 'Reading' : 'Preparing pages…')}
        </div>

        <div className="footer-progress">
          <div className="progress-track" aria-hidden="true">
            <div
              className="progress-fill"
              style={{ width: `${progressPercent}%` }}
            />
          </div>
          <span className="progress-text">
            {Math.round(progressPercent)}%
          </span>
        </div>

        <div className="footer-save-status" aria-live="polite">
          {saveState === 'saving' && 'Saving…'}
          {saveState === 'saved' && 'Saved'}
          {saveState === 'error' && 'Save failed'}
        </div>
      </footer>
    </div>
  )
}
