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
  saveReadingProgress,
  type Book,
  type ReadingProgressUpdate,
} from '../services/books'
import './ReaderPage.css'

type ReaderTheme = 'light' | 'dark'
type SaveState = 'idle' | 'saving' | 'saved' | 'error'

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
  const mountedRef = useRef(true)

  const [loadAttempt, setLoadAttempt] = useState(0)
  const [loadState, setLoadState] = useState<LoadState>({ status: 'loading' })
  const [tocItems, setTocItems] = useState<NavItem[]>([])
  const [tocOpen, setTocOpen] = useState(false)
  const [theme, setTheme] = useState<ReaderTheme>(readStoredTheme)
  const [fontSize, setFontSize] = useState<number>(readStoredFontSize)
  const [progressPercent, setProgressPercent] = useState<number>(0)
  const [chapterHref, setChapterHref] = useState<string | null>(null)
  const [saveState, setSaveState] = useState<SaveState>('idle')
  const [isReadyToRead, setIsReadyToRead] = useState(false)
  const [renderError, setRenderError] = useState<string | null>(null)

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

      saveReadingProgress(bookId, pending, keepalive)
        .then(() => {
          if (!keepalive && mountedRef.current) {
            setSaveState('saved')
          }
        })
        .catch(() => {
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

        currentCfiRef.current = initialCfi
        currentChapterRef.current = initialChapterHref
        currentPercentRef.current = initialProgressPercent

        setProgressPercent(initialProgressPercent)
        setChapterHref(initialChapterHref)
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
    const { epubBuffer, initialCfi } = loadState.data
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

      currentCfiRef.current = cfi
      currentChapterRef.current = nextChapter
      currentPercentRef.current = nextPercent

      setChapterHref(nextChapter)
      setProgressPercent(nextPercent)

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
      ? rendition.display(initialCfi).catch(() => rendition.display())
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
          const accuratePercent = clampPercent(
            epubBook.locations.percentageFromCfi(currentCfiRef.current) * 100,
          )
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
  }, [loadState, scheduleSave])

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
      } else if (event.key === 'Escape' && tocOpen) {
        setTocOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [loadState.status, tocOpen])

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
