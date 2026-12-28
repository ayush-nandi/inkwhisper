import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link, useParams } from 'react-router-dom'
import * as pdfjsLib from 'pdfjs-dist'
import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist/types/src/display/api'
import pdfWorkerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import 'pdfjs-dist/web/pdf_viewer.css'
import { BookChatDrawer } from '../components/BookChatDrawer'
import {
  IconAlert,
  IconArrowLeft,
  IconChevronLeft,
  IconChevronRight,
  IconMessage,
  IconMoon,
  IconSun,
} from '../components/Icons'
import {
  ApiError,
  fetchBook,
  fetchBookFile,
  fetchReadingProgress,
  saveReadingProgress,
  type Book,
  type PassageContext,
} from '../services/books'
import './PdfReaderPage.css'

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl

const THEME_STORAGE_KEY = 'inkwhisper-reader-theme'
const RECAP_COMPLETION_THRESHOLD = 98
const MIN_ZOOM = 0.5
const MAX_ZOOM = 2.5
const ZOOM_STEP = 0.15

function parseSavedPdfPage(cfi: string | null | undefined, maxPage: number): number {
  if (!cfi) {
    return 1
  }
  const match = cfi.trim().match(/^pdf:page:([1-9][0-9]*)$/)
  if (!match) {
    return 1
  }
  const parsed = Number(match[1])
  if (!Number.isFinite(parsed) || parsed < 1) {
    return 1
  }
  return Math.min(maxPage, parsed)
}

function calcPdfProgressPercent(page: number, totalPages: number): number {
  if (totalPages <= 1) {
    return 100
  }
  const clamped = Math.max(1, Math.min(totalPages, page))
  return Math.round((clamped / totalPages) * 10000) / 100
}

export function PdfReaderPage() {
  const { bookId } = useParams<{ bookId: string }>()

  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    try {
      return window.localStorage.getItem(THEME_STORAGE_KEY) === 'dark' ? 'dark' : 'light'
    } catch {
      return 'light'
    }
  })

  const [book, setBook] = useState<Book | null>(null)
  const [bookLanguageOverride, setBookLanguageOverride] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)

  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null)
  const [totalPages, setTotalPages] = useState(0)
  const [currentPage, setCurrentPage] = useState(1)
  const [pageInput, setPageInput] = useState('1')
  const [zoomMode, setZoomMode] = useState<'fit' | 'manual'>('fit')
  const [zoomScale, setZoomScale] = useState(1)
  const [renderingPage, setRenderingPage] = useState(false)
  const [renderError, setRenderError] = useState<string | null>(null)

  const [saveState, setSaveState] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle')
  const [chatOpen, setChatOpen] = useState(false)
  const [selectionPrompt, setSelectionPrompt] = useState<PassageContext | null>(null)
  const [pendingPassage, setPendingPassage] = useState<PassageContext | null>(null)

  const viewportRef = useRef<HTMLDivElement | null>(null)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const textLayerRef = useRef<HTMLDivElement | null>(null)
  const renderTaskRef = useRef<RenderTask | null>(null)
  const saveTimerRef = useRef<number | null>(null)
  const latestPageRef = useRef(1)
  const totalPagesRef = useRef(0)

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

  const persistPage = useCallback(
    async (page: number, numPages: number, keepalive = false) => {
      if (!bookId || numPages <= 0) {
        return
      }
      const bounded = Math.max(1, Math.min(numPages, page))
      const percent = calcPdfProgressPercent(bounded, numPages)
      const ref = `pdf:page:${bounded}`
      setSaveState('saving')
      try {
        await saveReadingProgress(
          bookId,
          { cfi: ref, chapter_href: ref, progress_percent: percent },
          keepalive,
        )
        setSaveState('saved')
      } catch {
        setSaveState('error')
      }
    },
    [bookId],
  )

  const scheduleSave = useCallback(
    (page: number, numPages: number) => {
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
      }
      saveTimerRef.current = window.setTimeout(() => {
        saveTimerRef.current = null
        void persistPage(page, numPages)
      }, 350)
    },
    [persistPage],
  )

  const saveProgressBeforeChat = useCallback(async () => {
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    await persistPage(latestPageRef.current, totalPagesRef.current)
  }, [persistPage])

  // Load metadata, saved progress, and PDF bytes via existing private API.
  useEffect(() => {
    if (!bookId) {
      return
    }
    let active = true
    let loadingTask: ReturnType<typeof pdfjsLib.getDocument> | null = null
    const controller = new AbortController()

    const init = async () => {
      setLoading(true)
      setLoadError(null)
      try {
        const [meta, progress, buffer] = await Promise.all([
          fetchBook(bookId, controller.signal),
          fetchReadingProgress(bookId, controller.signal),
          fetchBookFile(bookId, controller.signal),
        ])
        if (!active) {
          return
        }
        loadingTask = pdfjsLib.getDocument({
          data: new Uint8Array(buffer),
          useSystemFonts: true,
        })
        const loadedDoc = await loadingTask.promise
        if (!active) {
          void loadingTask.destroy()
          return
        }

        const count = loadedDoc.numPages
        const startPage = progress.has_progress ? parseSavedPdfPage(progress.cfi, count) : 1
        latestPageRef.current = startPage
        totalPagesRef.current = count

        setBook(meta)
        setPdfDoc(loadedDoc)
        setTotalPages(count)
        setCurrentPage(startPage)
        setPageInput(String(startPage))
        setSaveState(progress.has_progress ? 'saved' : 'idle')
      } catch (err) {
        if (!active || (err instanceof DOMException && err.name === 'AbortError')) {
          return
        }
        setLoadError(
          err instanceof ApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : 'Could not open this PDF.',
        )
      } finally {
        if (active) {
          setLoading(false)
        }
      }
    }

    void init()

    return () => {
      active = false
      controller.abort()
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      if (renderTaskRef.current) {
        renderTaskRef.current.cancel()
        renderTaskRef.current = null
      }
      if (loadingTask) {
        void loadingTask.destroy()
      }
    }
  }, [bookId])

  // Render ONLY the active page (lazy single-page rendering for large PDFs).
  useEffect(() => {
    if (!pdfDoc || !canvasRef.current || !viewportRef.current || totalPages === 0) {
      return
    }
    let cancelled = false
    setRenderingPage(true)
    setRenderError(null)
    setSelectionPrompt(null)

    const renderCurrent = async () => {
      if (renderTaskRef.current) {
        renderTaskRef.current.cancel()
        renderTaskRef.current = null
      }

      try {
        const page = await pdfDoc.getPage(currentPage)
        if (cancelled || !canvasRef.current || !viewportRef.current) {
          return
        }

        const baseViewport = page.getViewport({ scale: 1 })
        const availableWidth = Math.max(280, viewportRef.current.clientWidth - 40)
        const effectiveScale =
          zoomMode === 'fit'
            ? Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, availableWidth / baseViewport.width))
            : zoomScale

        const viewport = page.getViewport({ scale: effectiveScale })
        const outputScale = Math.min(window.devicePixelRatio || 1, 2)
        const canvas = canvasRef.current
        const ctx = canvas.getContext('2d')
        if (!ctx) {
          throw new Error('Canvas rendering context unavailable.')
        }

        canvas.width = Math.floor(viewport.width * outputScale)
        canvas.height = Math.floor(viewport.height * outputScale)
        canvas.style.width = `${Math.floor(viewport.width)}px`
        canvas.style.height = `${Math.floor(viewport.height)}px`

        const renderTask = page.render({
          canvas,
          canvasContext: ctx,
          viewport,
          transform: outputScale !== 1 ? [outputScale, 0, 0, outputScale, 0, 0] : undefined,
        })
        renderTaskRef.current = renderTask
        await renderTask.promise

        if (cancelled) {
          return
        }

        // Render selectable text layer aligned exactly over the PDF canvas.
        const textContainer = textLayerRef.current
        if (textContainer) {
          textContainer.replaceChildren()
          textContainer.style.width = `${Math.floor(viewport.width)}px`
          textContainer.style.height = `${Math.floor(viewport.height)}px`
          textContainer.style.setProperty('--total-scale-factor', String(viewport.scale))
          try {
            const textContent = await page.getTextContent()
            if (!cancelled) {
              const textLayer = new pdfjsLib.TextLayer({
                textContentSource: textContent,
                container: textContainer,
                viewport,
              })
              await textLayer.render()
            }
          } catch {
            // Non-fatal: scanned or unusual PDFs still display the rendered page canvas.
          }
        }
      } catch (err) {
        if (cancelled) {
          return
        }
        const name = err instanceof Error ? err.name : ''
        if (name === 'RenderingCancelledException') {
          return
        }
        setRenderError('Could not render this PDF page.')
      } finally {
        if (!cancelled) {
          setRenderingPage(false)
        }
      }
    }

    void renderCurrent()
    return () => {
      cancelled = true
      if (renderTaskRef.current) {
        renderTaskRef.current.cancel()
        renderTaskRef.current = null
      }
    }
  }, [currentPage, pdfDoc, totalPages, zoomMode, zoomScale])

  const goToPage = useCallback(
    (next: number) => {
      if (totalPages <= 0) {
        return
      }
      const bounded = Math.max(1, Math.min(totalPages, next))
      latestPageRef.current = bounded
      setCurrentPage(bounded)
      setPageInput(String(bounded))
      scheduleSave(bounded, totalPages)
    },
    [scheduleSave, totalPages],
  )

  const handlePageSubmit = (event: FormEvent) => {
    event.preventDefault()
    const parsed = Number.parseInt(pageInput, 10)
    if (Number.isFinite(parsed)) {
      goToPage(parsed)
    } else {
      setPageInput(String(currentPage))
    }
  }

  // Keyboard navigation (ArrowLeft / ArrowRight when not typing).
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable)
      ) {
        return
      }
      if (event.key === 'ArrowLeft') {
        goToPage(latestPageRef.current - 1)
      } else if (event.key === 'ArrowRight') {
        goToPage(latestPageRef.current + 1)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [goToPage])

  // Capture text selection for "Ask InkWhisper" inside the PDF text layer.
  const handleTextMouseUp = useCallback(() => {
    if (book?.extraction_status === 'no_text') {
      return
    }
    try {
      const selection = window.getSelection()?.toString() ?? ''
      const cleaned = selection.trim().replace(/\s+/g, ' ')
      if (cleaned.length < 3) {
        setSelectionPrompt(null)
        return
      }
      const ref = `pdf:page:${latestPageRef.current}`
      setSelectionPrompt({
        text: cleaned.slice(0, 6000),
        action: 'custom',
        cfi: ref,
        chapter_href: ref,
      })
    } catch {
      setSelectionPrompt(null)
    }
  }, [book?.extraction_status])

  const progressPercent = totalPages > 0 ? calcPdfProgressPercent(currentPage, totalPages) : 0
  const isCompleted = progressPercent >= RECAP_COMPLETION_THRESHOLD
  const currentRef = `pdf:page:${currentPage}`

  if (!bookId) {
    return (
      <div className={`pdf-shell ${theme === 'dark' ? 'pdf-theme-dark' : ''}`}>
        <div className="pdf-center-state" role="alert">
          <IconAlert size={22} />
          <h1>Missing book ID</h1>
          <Link to="/" className="btn btn--outline">
            Back to library
          </Link>
        </div>
      </div>
    )
  }

  if (loading) {
    return (
      <div className={`pdf-shell ${theme === 'dark' ? 'pdf-theme-dark' : ''}`}>
        <div className="pdf-center-state">
          <span className="spinner" aria-hidden="true" />
          <p>Opening PDF…</p>
        </div>
      </div>
    )
  }

  if (loadError || !book || !pdfDoc) {
    return (
      <div className={`pdf-shell ${theme === 'dark' ? 'pdf-theme-dark' : ''}`}>
        <div className="pdf-center-state" role="alert">
          <IconAlert size={22} />
          <h1>Could not open PDF</h1>
          <p>{loadError || 'This PDF file could not be loaded.'}</p>
          <Link to="/" className="btn btn--outline">
            Back to library
          </Link>
        </div>
      </div>
    )
  }

  return (
    <div className={`pdf-shell ${theme === 'dark' ? 'pdf-theme-dark' : ''}`}>
      <header className="pdf-toolbar">
        <div className="pdf-toolbar-left">
          <Link to="/" className="pdf-back-link">
            <IconArrowLeft size={15} />
            <span>Library</span>
          </Link>
          <span className="pdf-format-tag">PDF</span>
        </div>

        <h1 className="pdf-doc-title" title={book.title}>
          {book.title}
        </h1>

        <div className="pdf-toolbar-right">
          <div className="pdf-zoom-controls" aria-label="Zoom controls">
            <button
              type="button"
              className="pdf-ctrl-btn"
              onClick={() => {
                setZoomMode('manual')
                setZoomScale((s) => Math.max(MIN_ZOOM, Math.round((s - ZOOM_STEP) * 100) / 100))
              }}
              aria-label="Zoom out"
            >
              −
            </button>
            <button
              type="button"
              className="pdf-ctrl-btn pdf-fit-btn"
              onClick={() => setZoomMode('fit')}
              aria-pressed={zoomMode === 'fit'}
            >
              Fit
            </button>
            <button
              type="button"
              className="pdf-ctrl-btn"
              onClick={() => {
                setZoomMode('manual')
                setZoomScale((s) => Math.min(MAX_ZOOM, Math.round((s + ZOOM_STEP) * 100) / 100))
              }}
              aria-label="Zoom in"
            >
              +
            </button>
          </div>

          <button
            type="button"
            className="pdf-ctrl-btn"
            onClick={toggleTheme}
            aria-label={theme === 'dark' ? 'Switch to Paper theme' : 'Switch to Night theme'}
          >
            {theme === 'dark' ? <IconSun size={15} /> : <IconMoon size={15} />}
          </button>

          <button
            type="button"
            className={`pdf-ctrl-btn pdf-companion-btn ${chatOpen ? 'is-active' : ''}`}
            onClick={() => {
              void saveProgressBeforeChat()
              setChatOpen((prev) => !prev)
            }}
            aria-expanded={chatOpen}
          >
            <IconMessage size={15} />
            <span className="pdf-btn-label">Companion</span>
          </button>
        </div>
      </header>

      {book.extraction_status === 'no_text' && (
        <div className="pdf-notice-bar" role="status">
          <IconAlert size={15} />
          <span>
            {book.extraction_error ||
              'This PDF appears to be scanned or image-only. Reading works normally, but AI features require text-based PDFs (OCR is not supported yet).'}
          </span>
        </div>
      )}

      <div className="pdf-workspace">
        <main
          ref={viewportRef}
          className="pdf-viewport"
          onMouseUp={handleTextMouseUp}
          aria-label="PDF document viewer"
        >
          {selectionPrompt && (
            <div className="pdf-selection-bar">
              <button
                type="button"
                className="pdf-ask-btn"
                onClick={() => {
                  setPendingPassage(selectionPrompt)
                  setSelectionPrompt(null)
                  void saveProgressBeforeChat()
                  setChatOpen(true)
                }}
              >
                Ask InkWhisper
              </button>
            </div>
          )}

          {renderError ? (
            <div className="pdf-center-state" role="alert">
              <IconAlert size={20} />
              <p>{renderError}</p>
            </div>
          ) : (
            <div className="pdf-page-frame" aria-busy={renderingPage}>
              <canvas ref={canvasRef} className="pdf-canvas" />
              <div ref={textLayerRef} className="textLayer pdf-text-layer" />
            </div>
          )}
        </main>

        {chatOpen && (
          <BookChatDrawer
            bookId={book.id}
            bookTitle={book.title}
            bookLanguage={bookLanguageOverride || book.language || book.detected_language || 'en-IN'}
            currentCfi={currentRef}
            isCompleted={isCompleted}
            progressPercent={progressPercent}
            isReadyToRead={book.extraction_status !== 'no_text'}
            pendingPassage={pendingPassage}
            onClearPendingPassage={() => setPendingPassage(null)}
            onBookLanguageUpdated={(lang) => setBookLanguageOverride(lang)}
            onSaveProgressBeforeChat={saveProgressBeforeChat}
            onClose={() => setChatOpen(false)}
          />
        )}
      </div>

      <footer className="pdf-footer">
        <div className="pdf-page-nav">
          <button
            type="button"
            className="pdf-ctrl-btn"
            onClick={() => goToPage(currentPage - 1)}
            disabled={currentPage <= 1}
            aria-label="Previous page"
          >
            <IconChevronLeft size={17} />
          </button>

          <form onSubmit={handlePageSubmit} className="pdf-page-form">
            <label htmlFor="pdf-page-input" className="visually-hidden">
              Current page number
            </label>
            <input
              id="pdf-page-input"
              type="number"
              min={1}
              max={totalPages}
              value={pageInput}
              onChange={(e) => setPageInput(e.target.value)}
              className="pdf-page-input"
            />
            <span className="pdf-page-total">/ {totalPages}</span>
          </form>

          <button
            type="button"
            className="pdf-ctrl-btn"
            onClick={() => goToPage(currentPage + 1)}
            disabled={currentPage >= totalPages}
            aria-label="Next page"
          >
            <IconChevronRight size={17} />
          </button>
        </div>

        <div className="pdf-progress-wrap">
          <div className="archival-progress-track" aria-hidden="true">
            <div className="archival-progress-fill" style={{ width: `${progressPercent}%` }} />
          </div>
          <span className="pdf-progress-pct">{Math.round(progressPercent)}%</span>
        </div>

        <span className="pdf-save-status" aria-live="polite">
          {saveState === 'saving'
            ? 'Saving…'
            : saveState === 'saved'
              ? 'Saved'
              : saveState === 'error'
                ? 'Save failed'
                : ''}
        </span>
      </footer>
    </div>
  )
}
