import ePub, {
  type Book as EpubBook,
  type NavItem,
  type Rendition,
} from 'epubjs'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { BookChatDrawer } from '../components/BookChatDrawer'
import { RecapAudioPlayer } from '../components/RecapAudioPlayer'
import {
  IconArrowLeft,
  IconChevronLeft,
  IconChevronRight,
  IconList,
  IconMessage,
  IconMoon,
  IconSliders,
  IconSun,
  IconX,
} from '../components/Icons'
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
  type PassageContext,
  type ReadingProgressUpdate,
  type RecapResponse,
} from '../services/books'
import './ReaderPage.css'

type ReaderTheme = 'light' | 'dark'
type SaveState = 'idle' | 'saving' | 'saved' | 'error'
type RestorationState =
  | 'idle'
  | 'initializing'
  | 'restoring'
  | 'ready'
  | 'failed'
type RecapMode = 'partial' | 'full'

interface SavedReadingTarget {
  cfi: string
  chapterHref: string | null
  progressPercent: number
}

interface ParsedCfiParts {
  spinePath: string
  contentSteps: number[]
}

const MAX_CFI_STEP_DELTA = 30
const MAX_RESTORE_PERCENT_DELTA = 1.5
const MAX_ADJACENT_SPINE_PERCENT_DELTA = 0.5
const MAX_FALLBACK_PERCENT_DELTA = 2.0
const MAX_RESTORE_ATTEMPTS = 3

function parseCfiLocationParts(cfi: string): ParsedCfiParts | null {
  const match = cfi.trim().match(/^epubcfi\((.+)\)$/)
  if (!match) {
    return null
  }
  const inner = match[1]
  // For range CFIs like epubcfi(/6/8!/4/10,/1:0,/1:5), take base + start path.
  const segments = inner.split(',')
  const path = segments.length >= 2 ? `${segments[0]}${segments[1]}` : inner
  const bangIndex = path.indexOf('!')
  if (bangIndex === -1) {
    return null
  }

  const spinePath = path.slice(0, bangIndex)
  const contentPart = path.slice(bangIndex + 1).split(':')[0]
  const contentSteps = contentPart
    .split('/')
    .filter((segment) => /^\d+$/.test(segment))
    .map((segment) => Number(segment))

  return {
    spinePath,
    contentSteps,
  }
}

function isCfiNearTarget(
  actualCfi: string | null,
  targetCfi: string,
  options?: {
    actualPercent?: number | null
    targetPercent?: number | null
    locationsReady?: boolean
  },
): boolean {
  if (!actualCfi) {
    return false
  }
  if (actualCfi === targetCfi) {
    return true
  }

  const actual = parseCfiLocationParts(actualCfi)
  const target = parseCfiLocationParts(targetCfi)
  const actualPercent = options?.actualPercent ?? null
  const targetPercent = options?.targetPercent ?? null
  const hasPercents =
    Boolean(options?.locationsReady) &&
    actualPercent !== null &&
    targetPercent !== null &&
    Number.isFinite(actualPercent) &&
    Number.isFinite(targetPercent)

  if (!actual || !target) {
    return (
      hasPercents &&
      Math.abs(actualPercent - targetPercent) <= MAX_RESTORE_PERCENT_DELTA
    )
  }

  if (actual.spinePath !== target.spinePath) {
    return (
      hasPercents &&
      Math.abs(actualPercent - targetPercent) <= MAX_ADJACENT_SPINE_PERCENT_DELTA
    )
  }

  if (
    hasPercents &&
    Math.abs(actualPercent - targetPercent) <= MAX_RESTORE_PERCENT_DELTA
  ) {
    return true
  }

  // If locations are ready and percentage clearly disagrees, reject even if step delta is small.
  if (
    hasPercents &&
    Math.abs(actualPercent - targetPercent) > MAX_RESTORE_PERCENT_DELTA
  ) {
    return false
  }

  if (actual.contentSteps.length === 0 || target.contentSteps.length === 0) {
    return false
  }

  const minLen = Math.min(actual.contentSteps.length, target.contentSteps.length)
  let firstDiff = -1
  for (let i = 0; i < minLen; i += 1) {
    if (actual.contentSteps[i] !== target.contentSteps[i]) {
      firstDiff = i
      break
    }
  }

  if (firstDiff === -1) {
    // Identical path prefix (only deeper inline offset or char offset differs).
    return true
  }

  // Step 0 separates top-level document nodes (e.g. head vs body); require exact match.
  if (firstDiff === 0) {
    return false
  }

  return (
    Math.abs(actual.contentSteps[firstDiff] - target.contentSteps[firstDiff]) <=
    MAX_CFI_STEP_DELTA
  )
}

function waitForAnimationFrame(): Promise<void> {
  return new Promise((resolve) => {
    window.requestAnimationFrame(() => resolve())
  })
}

async function waitForLayoutSettle(delayMs = 0): Promise<void> {
  if (typeof document !== 'undefined' && 'fonts' in document) {
    try {
      await document.fonts.ready
    } catch {
      // Non-fatal: continue settling via animation frames.
    }
  }
  await waitForAnimationFrame()
  await waitForAnimationFrame()
  if (delayMs > 0) {
    await new Promise<void>((resolve) => {
      window.setTimeout(resolve, delayMs)
    })
    await waitForAnimationFrame()
  }
}

function getCurrentRenditionCfi(rendition: Rendition): string | null {
  try {
    const location = rendition.currentLocation() as
      | { start?: { cfi?: string } }
      | undefined
    return location?.start?.cfi ?? null
  } catch {
    return null
  }
}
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
const FULL_RECAP_TIMEOUT_MS = 180_000
const FULL_AUDIO_TIMEOUT_MS = 180_000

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

function summarizeAudioUrl(rawUrl: string): {
  origin: string
  pathname: string
  hasTokenParam: boolean
} {
  try {
    const parsed = new URL(rawUrl, window.location.origin)
    return {
      origin: parsed.origin,
      pathname: parsed.pathname,
      hasTokenParam: parsed.searchParams.has('token'),
    }
  } catch {
    return {
      origin: 'unparseable',
      pathname: '',
      hasTokenParam: rawUrl.includes('token='),
    }
  }
}

function nowMs(): number {
  return performance.now()
}

function elapsedMsSince(startedAt: number): number {
  return Math.round(performance.now() - startedAt)
}

function describeMediaError(audio: HTMLAudioElement): {
  code: number | null
  message: string | null
  networkState: number
  readyState: number
} {
  return {
    code: audio.error?.code ?? null,
    message: audio.error?.message || null,
    networkState: audio.networkState,
    readyState: audio.readyState,
  }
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

// Apply theme colors with `!important` on readable elements so embedded EPUB
// stylesheets (e.g. `p { color: #000 }`, `color: initial`, `.calibre { color }`)
// and inline `style="color:..."` attributes cannot break Night/Paper contrast.
// Deliberately leaves font-family, font-size, alignment, and spacing untouched
// to preserve original typography across all languages and scripts.
const READABLE_TEXT_ELEMENTS =
  ':where(p, div, span, li, ul, ol, dl, dt, dd, blockquote, h1, h2, h3, h4, h5, h6, table, thead, tbody, tfoot, tr, td, th, caption, figure, figcaption, article, section, header, footer, aside, main, nav, em, strong, b, i, u, s, del, ins, small, sub, sup, mark, cite, q, abbr, dfn, time, address, pre, code, kbd, samp, var, font, label, summary, details, ruby, rt, rp)'

const READER_THEMES: Record<ReaderTheme, Record<string, Record<string, string>>> = {
  light: {
    html: {
      'background-color': '#f5f1e8 !important',
      'color-scheme': 'light',
    },
    'body.light': {
      color: '#20211f !important',
      'background-color': '#f5f1e8 !important',
      background: '#f5f1e8 !important',
      'line-height': '1.7',
    },
    [`body.light ${READABLE_TEXT_ELEMENTS}`]: {
      color: 'inherit !important',
      'background-color': 'transparent !important',
    },
    'body.light a, body.light a:link, body.light a:visited, body.light a *': {
      color: '#a6382d !important',
      'background-color': 'transparent !important',
    },
    'body.light ::selection': {
      background: 'rgba(166, 56, 45, 0.22) !important',
      color: '#20211f !important',
    },
  },
  dark: {
    html: {
      'background-color': '#191815 !important',
      'color-scheme': 'dark',
    },
    'body.dark': {
      color: '#e8e2d7 !important',
      'background-color': '#191815 !important',
      background: '#191815 !important',
      'line-height': '1.7',
    },
    [`body.dark ${READABLE_TEXT_ELEMENTS}`]: {
      color: 'inherit !important',
      'background-color': 'transparent !important',
    },
    'body.dark a, body.dark a:link, body.dark a:visited, body.dark a *': {
      color: '#df8c7e !important',
      'background-color': 'transparent !important',
    },
    'body.dark ::selection': {
      background: 'rgba(223, 140, 126, 0.34) !important',
      color: '#f5f1e8 !important',
    },
  },
}

// epubjs appends a separate <style id="epubjs-inserted-css-<name>"> per theme
// and never removes or reorders earlier ones, so switching back to a previously
// used theme loses the cascade to the later <style> tag and duplicates rules.
function clearReaderThemeStylesheets(rendition: Rendition): void {
  const contentsResult: unknown = rendition.getContents()
  const contentsList = Array.isArray(contentsResult)
    ? contentsResult
    : [contentsResult]
  for (const contents of contentsList) {
    const doc = (contents as { document?: Document } | null | undefined)?.document
    if (!doc) {
      continue
    }
    doc.getElementById('epubjs-inserted-css-light')?.remove()
    doc.getElementById('epubjs-inserted-css-dark')?.remove()
  }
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

function normalizeFullHref(href: string): string {
  return href.replace(/^\.\//, '').replace(/^\//, '').toLowerCase()
}

function matchesBaseHref(activeBase: string, itemBase: string): boolean {
  if (!itemBase) {
    return false
  }
  return activeBase === itemBase || activeBase.endsWith(`/${itemBase}`)
}

function findActiveTocKey(items: NavItem[], activeHref: string | null): string | null {
  if (!activeHref) {
    return null
  }
  const fullTarget = normalizeFullHref(activeHref)
  const baseTarget = normalizeHref(activeHref)

  const searchExact = (nodes: NavItem[], prefix = ''): string | null => {
    for (let i = 0; i < nodes.length; i += 1) {
      const node = nodes[i]
      const key = prefix ? `${prefix}-${i}` : `${i}`
      if (node.href && normalizeFullHref(node.href) === fullTarget) {
        return key
      }
      if (node.subitems && node.subitems.length > 0) {
        const nested = searchExact(node.subitems, key)
        if (nested) {
          return nested
        }
      }
    }
    return null
  }

  if (fullTarget.includes('#')) {
    const exactMatch = searchExact(items)
    if (exactMatch) {
      return exactMatch
    }
  }

  const searchBase = (nodes: NavItem[], prefix = ''): string | null => {
    for (let i = 0; i < nodes.length; i += 1) {
      const node = nodes[i]
      const key = prefix ? `${prefix}-${i}` : `${i}`
      if (node.href && matchesBaseHref(baseTarget, normalizeHref(node.href))) {
        return key
      }
      if (node.subitems && node.subitems.length > 0) {
        const nested = searchBase(node.subitems, key)
        if (nested) {
          return nested
        }
      }
    }
    return null
  }

  return searchBase(items)
}

function findChapterLabel(items: NavItem[], chapterHref: string | null): string | null {
  if (!chapterHref) {
    return null
  }
  const target = normalizeHref(chapterHref)
  for (const item of items) {
    const itemBase = normalizeHref(item.href)
    if (matchesBaseHref(target, itemBase)) {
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
  activeKey: string | null
  onSelect: (href: string) => void
  depth?: number
  prefix?: string
}

function TocList({
  items,
  activeKey,
  onSelect,
  depth = 0,
  prefix = '',
}: TocListProps) {
  return (
    <ul className={depth === 0 ? 'toc-list' : 'toc-sublist'}>
      {items.map((item, index) => {
        const nodeKey = prefix ? `${prefix}-${index}` : `${index}`
        const isActive = activeKey === nodeKey
        const isNested = depth > 0
        const hasChildren = Boolean(item.subitems && item.subitems.length > 0)

        return (
          <li key={`${nodeKey}-${item.href}`} className="toc-node">
            <button
              type="button"
              className={`toc-item ${isNested ? 'toc-item-nested' : 'toc-item-top'} ${isActive ? 'toc-item-active' : ''}`}
              aria-current={isActive ? 'location' : undefined}
              data-toc-active={isActive ? 'true' : undefined}
              onClick={() => onSelect(item.href)}
            >
              <span className="toc-item-label">{item.label.trim()}</span>
            </button>
            {hasChildren && (
              <TocList
                items={item.subitems!}
                activeKey={activeKey}
                onSelect={onSelect}
                depth={depth + 1}
                prefix={nodeKey}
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
  const savedTargetRef = useRef<SavedReadingTarget | null>(null)
  const restorationStateRef = useRef<RestorationState>('idle')
  const userNavigatedRef = useRef(false)
  const currentCfiRef = useRef<string | null>(null)
  const currentChapterRef = useRef<string | null>(null)
  const currentPercentRef = useRef<number>(0)
  const suppressSaveCountRef = useRef(0)
  const saveTimerRef = useRef<number | null>(null)
  const pendingPayloadRef = useRef<ReadingProgressUpdate | null>(null)
  const saveSeqRef = useRef(0)
  const latestCompletedSeqRef = useRef(0)
  const inFlightSaveAbortRef = useRef<AbortController | null>(null)
  const lastAppliedThemeRef = useRef<ReaderTheme | null>(null)
  const lastAppliedFontSizeRef = useRef<number | null>(null)
  const mountedRef = useRef(true)

  const [loadAttempt, setLoadAttempt] = useState(0)
  const [loadState, setLoadState] = useState<LoadState>({ status: 'loading' })
  const [tocItems, setTocItems] = useState<NavItem[]>([])
  const [tocOpen, setTocOpen] = useState(false)
  const tocScrollRef = useRef<HTMLDivElement | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const settingsWrapRef = useRef<HTMLDivElement | null>(null)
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
  const [chatOpen, setChatOpen] = useState(false)
  const [selectionPrompt, setSelectionPrompt] = useState<PassageContext | null>(null)
  const [pendingPassage, setPendingPassage] = useState<PassageContext | null>(null)
  const [bookLanguageOverride, setBookLanguageOverride] = useState<string | null>(null)
  const [recapMode, setRecapMode] = useState<RecapMode>('partial')
  const [recapState, setRecapState] = useState<RecapState>({ status: 'idle' })
  const [fullRecapState, setFullRecapState] = useState<FullBookRecapState>({
    status: 'idle',
  })
  const [recapAudioState, setRecapAudioState] = useState<RecapAudioState>({
    status: 'idle',
  })
  const [fullRecapElapsedSec, setFullRecapElapsedSec] = useState(0)
  const [fullAudioElapsedSec, setFullAudioElapsedSec] = useState(0)
  const recapAbortRef = useRef<AbortController | null>(null)
  const audioAbortRef = useRef<AbortController | null>(null)
  const fullRecapInFlightRef = useRef(false)
  const fullAudioInFlightRef = useRef(false)
  const audioObjectUrlRef = useRef<string | null>(null)
  const audioElementRef = useRef<HTMLAudioElement | null>(null)
  const handleAudioElementChange = useCallback((el: HTMLAudioElement | null) => {
    audioElementRef.current = el
  }, [])
  const currentRecapCfiRef = useRef<string | null>(null)
  const refreshedSignedUrlKeyRef = useRef<string | null>(null)

  const invalidateRecapAudio = useCallback(() => {
    audioAbortRef.current?.abort()
    audioAbortRef.current = null
    fullAudioInFlightRef.current = false
    if (audioObjectUrlRef.current) {
      URL.revokeObjectURL(audioObjectUrlRef.current)
      audioObjectUrlRef.current = null
    }
    setRecapAudioState((previous) =>
      previous.status === 'idle' ? previous : { status: 'idle' },
    )
  }, [])

  // Track elapsed seconds for separate text recap and audio generation loading states.
  const isFullRecapGenerating = fullRecapState.status === 'generating'
  useEffect(() => {
    if (!isFullRecapGenerating) {
      return
    }
    const timer = window.setInterval(() => {
      setFullRecapElapsedSec((prev) => prev + 1)
    }, 1000)
    return () => {
      window.clearInterval(timer)
      setFullRecapElapsedSec(0)
    }
  }, [isFullRecapGenerating])

  const isFullAudioGenerating =
    recapAudioState.status === 'loading' &&
    recapAudioState.recapKey.startsWith('full:')
  useEffect(() => {
    if (!isFullAudioGenerating) {
      return
    }
    const timer = window.setInterval(() => {
      setFullAudioElapsedSec((prev) => prev + 1)
    }, 1000)
    return () => {
      window.clearInterval(timer)
      setFullAudioElapsedSec(0)
    }
  }, [isFullAudioGenerating])

  const themeRef = useRef<ReaderTheme>(theme)
  const fontSizeRef = useRef<number>(fontSize)
  useEffect(() => {
    themeRef.current = theme
  }, [theme])
  useEffect(() => {
    fontSizeRef.current = fontSize
  }, [fontSize])

  const markUserNavigation = useCallback(
    (source: string) => {
      userNavigatedRef.current = true
      if (restorationStateRef.current === 'failed') {
        restorationStateRef.current = 'ready'
        console.debug('[InkWhisper:progress] restore:unlocked_by_user', {
          bookId,
          source,
        })
      }
    },
    [bookId],
  )

  const commitSave = useCallback(
    (payload: ReadingProgressUpdate, keepalive = false): Promise<void> => {
      if (!bookId) {
        return Promise.resolve()
      }

      // Abort any older in-flight non-keepalive request so it cannot overwrite newer progress.
      if (inFlightSaveAbortRef.current) {
        inFlightSaveAbortRef.current.abort()
        inFlightSaveAbortRef.current = null
      }

      const controller = keepalive ? null : new AbortController()
      inFlightSaveAbortRef.current = controller

      if (!keepalive && mountedRef.current) {
        setSaveState('saving')
      }

      const seq = ++saveSeqRef.current
      console.debug('[InkWhisper:progress] save:start', {
        seq,
        bookId,
        cfi: payload.cfi,
        chapterHref: payload.chapter_href,
        progressPercent: payload.progress_percent,
        keepalive,
      })

      return saveReadingProgress(bookId, payload, keepalive, controller?.signal)
        .then((saved) => {
          if (inFlightSaveAbortRef.current === controller) {
            inFlightSaveAbortRef.current = null
          }
          if (seq < latestCompletedSeqRef.current) {
            console.debug('[InkWhisper:progress] save:stale_ignored', {
              seq,
              latestCompletedSeq: latestCompletedSeqRef.current,
              bookId,
            })
            return
          }
          latestCompletedSeqRef.current = seq
          console.debug('[InkWhisper:progress] save:ok', {
            seq,
            bookId,
            cfi: saved.cfi,
            progressPercent: saved.progress_percent,
            updatedAt: saved.updated_at,
          })
          if (!keepalive && mountedRef.current && seq === saveSeqRef.current) {
            setSaveState('saved')
          }
        })
        .catch((error: unknown) => {
          if (inFlightSaveAbortRef.current === controller) {
            inFlightSaveAbortRef.current = null
          }
          if (error instanceof DOMException && error.name === 'AbortError') {
            console.debug('[InkWhisper:progress] save:aborted', {
              seq,
              bookId,
            })
            return
          }
          console.debug('[InkWhisper:progress] save:error', {
            seq,
            bookId,
            error: error instanceof Error ? error.name : 'unknown',
          })
          if (!keepalive && mountedRef.current && seq === saveSeqRef.current) {
            setSaveState('error')
          }
          throw error
        })
    },
    [bookId],
  )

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

      void commitSave(pending, keepalive).catch(() => {
        // Error state and diagnostic log are already handled inside commitSave.
      })
    },
    [bookId, commitSave],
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

  const handleCloseRecap = useCallback(() => {
    recapAbortRef.current?.abort()
    recapAbortRef.current = null
    fullRecapInFlightRef.current = false
    setFullRecapState((previous) =>
      previous.status === 'saving_location' || previous.status === 'generating'
        ? { status: 'idle' }
        : previous,
    )
    setRecapState((previous) =>
      previous.status === 'saving_location' || previous.status === 'generating'
        ? { status: 'idle' }
        : previous,
    )
    setRecapOpen(false)
  }, [])

  // Close display popover on outside click and close overlays on Escape.
  useEffect(() => {
    if (!settingsOpen && !tocOpen && !recapOpen && !chatOpen) {
      return
    }
    const handlePointerDown = (event: MouseEvent) => {
      if (
        settingsOpen &&
        settingsWrapRef.current &&
        !settingsWrapRef.current.contains(event.target as Node)
      ) {
        setSettingsOpen(false)
      }
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') {
        return
      }
      if (settingsOpen) {
        setSettingsOpen(false)
      } else if (chatOpen) {
        setChatOpen(false)
      } else if (recapOpen) {
        handleCloseRecap()
      } else if (tocOpen) {
        setTocOpen(false)
      }
    }
    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [settingsOpen, tocOpen, recapOpen, chatOpen, handleCloseRecap])

  // Bring the active chapter into view once when the Contents panel opens.
  useEffect(() => {
    if (!tocOpen) {
      return
    }
    const container = tocScrollRef.current
    if (!container) {
      return
    }
    const activeEl = container.querySelector<HTMLElement>('[data-toc-active="true"]')
    activeEl?.scrollIntoView({ block: 'nearest' })
  }, [tocOpen])

  // Load book metadata, saved progress, and EPUB bytes from the backend.
  useEffect(() => {
    if (!bookId) {
      return
    }
    const controller = new AbortController()
    let active = true

    restorationStateRef.current = 'initializing'
    userNavigatedRef.current = false
    savedTargetRef.current = null
    currentRecapCfiRef.current = null
    refreshedSignedUrlKeyRef.current = null
    recapAbortRef.current?.abort()
    recapAbortRef.current = null
    audioAbortRef.current?.abort()
    audioAbortRef.current = null
    fullRecapInFlightRef.current = false
    fullAudioInFlightRef.current = false
    if (audioObjectUrlRef.current) {
      URL.revokeObjectURL(audioObjectUrlRef.current)
      audioObjectUrlRef.current = null
    }
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    pendingPayloadRef.current = null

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

        savedTargetRef.current = initialCfi
          ? {
              cfi: initialCfi,
              chapterHref: initialChapterHref,
              progressPercent: initialProgressPercent,
            }
          : null

        currentCfiRef.current = initialCfi
        currentChapterRef.current = initialChapterHref
        currentPercentRef.current = initialProgressPercent

        setCurrentCfi(initialCfi)
        setProgressPercent(initialProgressPercent)
        setChapterHref(initialChapterHref)
        setIsBookAtEnd(initialProgressPercent >= COMPLETION_THRESHOLD_PERCENT)
        setSaveState(progress.has_progress ? 'saved' : 'idle')
        setRecapOpen(false)
        setChatOpen(false)
        setRecapState({ status: 'idle' })
        setFullRecapState({ status: 'idle' })
        setRecapAudioState({ status: 'idle' })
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
    const {
      epubBuffer,
      initialCfi,
      initialChapterHref,
      initialProgressPercent,
      book: loadedBook,
    } = loadState.data
    const activeBookId = loadedBook.id
    let cancelled = false

    savedTargetRef.current = initialCfi
      ? {
          cfi: initialCfi,
          chapterHref: initialChapterHref,
          progressPercent: initialProgressPercent,
        }
      : null
    restorationStateRef.current = 'initializing'
    userNavigatedRef.current = false
    suppressSaveCountRef.current = 0
    lastAppliedThemeRef.current = themeRef.current
    lastAppliedFontSizeRef.current = fontSizeRef.current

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

    let latestObservedCfi: string | null = null
    let latestObservedChapter: string | null = null
    let latestObservedPercent: number | null = null
    let latestObservedAtEnd = false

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

      latestObservedCfi = cfi
      latestObservedChapter = nextChapter
      latestObservedPercent = nextPercent
      latestObservedAtEnd = reachedEnd

      const restorationState = restorationStateRef.current
      const suppressCount = suppressSaveCountRef.current
      const canSave = restorationState === 'ready' && suppressCount === 0

      console.debug('[InkWhisper:progress] relocated', {
        bookId: activeBookId,
        cfi,
        chapterHref: nextChapter,
        nextPercent,
        rawStartPercentage: location.start?.percentage ?? null,
        locationsReady: locationsReadyRef.current,
        atEnd: reachedEnd,
        restorationState,
        suppressCount,
        willSave: canSave,
      })

      // Keep saved progress intact in refs/UI while initializing, restoring, or failed.
      if (restorationState !== 'ready' && !userNavigatedRef.current) {
        console.debug('[InkWhisper:progress] save:skipped', {
          bookId: activeBookId,
          reason: `restoration_${restorationState}`,
          observedCfi: cfi,
          savedCfi: savedTargetRef.current?.cfi ?? null,
        })
        return
      }

      currentCfiRef.current = cfi
      currentChapterRef.current = nextChapter
      currentPercentRef.current = nextPercent

      setCurrentCfi(cfi)
      setChapterHref(nextChapter)
      setProgressPercent(nextPercent)
      setSelectionPrompt(null)
      if (reachedEnd || nextPercent >= COMPLETION_THRESHOLD_PERCENT) {
        setIsBookAtEnd(true)
      }

      if (currentRecapCfiRef.current && currentRecapCfiRef.current !== cfi) {
        invalidateRecapAudio()
      }

      if (!canSave) {
        console.debug('[InkWhisper:progress] save:skipped', {
          bookId: activeBookId,
          reason: suppressCount > 0 ? 'suppressed' : `restoration_${restorationState}`,
          observedCfi: cfi,
        })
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
        markUserNavigation('iframe_arrow_left')
        void rendition.prev()
      } else if (event.key === 'ArrowRight') {
        markUserNavigation('iframe_arrow_right')
        void rendition.next()
      }
    }

    const handleTextSelected = (
      cfiRange: string,
      contents?: { window?: Window },
    ) => {
      try {
        const selected = contents?.window?.getSelection?.()?.toString?.() ?? ''
        const cleaned = selected.trim().replace(/\s+/g, ' ')
        if (cleaned.length < 3) {
          setSelectionPrompt(null)
          return
        }
        const bounded = cleaned.slice(0, 6000)
        setSelectionPrompt({
          text: bounded,
          action: 'custom',
          cfi: cfiRange || currentCfiRef.current,
          chapter_href: currentChapterRef.current,
        })
      } catch {
        setSelectionPrompt(null)
      }
    }

    rendition.on('relocated', handleRelocated)
    rendition.on('keyup', handleKeyUp)
    rendition.on('selected', handleTextSelected)

    const applyRestoredDisplayState = (
      cfi: string,
      chapter: string | null,
      percent: number,
      atEnd: boolean,
    ) => {
      currentCfiRef.current = cfi
      currentChapterRef.current = chapter
      currentPercentRef.current = percent
      setCurrentCfi(cfi)
      setChapterHref(chapter)
      setProgressPercent(percent)
      if (atEnd || percent >= COMPLETION_THRESHOLD_PERCENT) {
        setIsBookAtEnd(true)
      }
    }

    const attemptDisplayTarget = async (
      targetCfi: string,
      attemptLabel: string,
      settleDelayMs: number,
    ): Promise<{
      matched: boolean
      actualCfi: string | null
      actualPercent: number | null
      threw: boolean
    }> => {
      latestObservedCfi = null
      latestObservedChapter = null
      latestObservedPercent = null
      latestObservedAtEnd = false

      console.debug('[InkWhisper:progress] restore:attempt', {
        bookId: activeBookId,
        attempt: attemptLabel,
        targetCfi,
        locationsReady: locationsReadyRef.current,
      })

      suppressSaveCountRef.current += 1
      let threw = false
      try {
        await rendition.display(targetCfi)
        await waitForLayoutSettle(settleDelayMs)
      } catch (error: unknown) {
        threw = true
        console.debug('[InkWhisper:progress] restore:attempt_error', {
          bookId: activeBookId,
          attempt: attemptLabel,
          targetCfi,
          error: error instanceof Error ? error.message : 'unknown',
        })
      } finally {
        suppressSaveCountRef.current = Math.max(
          0,
          suppressSaveCountRef.current - 1,
        )
      }

      if (cancelled || userNavigatedRef.current) {
        return {
          matched: false,
          actualCfi: latestObservedCfi,
          actualPercent: latestObservedPercent,
          threw,
        }
      }

      const actualCfi = latestObservedCfi ?? getCurrentRenditionCfi(rendition)
      let actualPercent: number | null = latestObservedPercent
      if (actualCfi && locationsReadyRef.current) {
        const computed = clampPercent(
          epubBook.locations.percentageFromCfi(actualCfi) * 100,
        )
        actualPercent = latestObservedAtEnd ? 100 : computed
      }

      const matched =
        !threw &&
        isCfiNearTarget(actualCfi, targetCfi, {
          actualPercent,
          targetPercent: initialProgressPercent,
          locationsReady: locationsReadyRef.current,
        })

      console.debug('[InkWhisper:progress] restore:verify', {
        bookId: activeBookId,
        attempt: attemptLabel,
        targetCfi,
        actualCfi,
        targetPercent: initialProgressPercent,
        actualPercent,
        locationsReady: locationsReadyRef.current,
        matched,
        threw,
      })

      return { matched, actualCfi, actualPercent, threw }
    }

    const initializeReader = async () => {
      try {
        await epubBook.ready
        if (cancelled) {
          return
        }

        // Handle structurally inconsistent EPUBs (e.g., spine itemref pointing to a
        // missing manifest entry such as `idref="cover"`): mark unresolved sections
        // non-linear in memory WITHOUT removing them from spineItems so every valid
        // chapter keeps its exact original OPF spine index and CFI mapping.
        const rawSpineItems =
          ((epubBook.spine as unknown as { spineItems?: Array<{
            index: number
            idref?: string
            href?: string
            url?: string
            linear: boolean
            properties?: string[]
          }> })?.spineItems) ?? []
        const validReadableSections: typeof rawSpineItems = []
        for (const section of rawSpineItems) {
          const hasTarget = Boolean(section.href && section.url)
          if (!hasTarget) {
            if (section.linear) {
              console.warn(
                '[InkWhisper:epub] Skipping unresolved spine item missing from manifest',
                { bookId: activeBookId, index: section.index, idref: section.idref },
              )
              section.linear = false
            }
            continue
          }
          if (section.linear) {
            const props = Array.isArray(section.properties) ? section.properties : []
            if (!props.includes('nav')) {
              validReadableSections.push(section)
            }
          }
        }

        if (validReadableSections.length === 0) {
          setRenderError('This EPUB has no readable chapters.')
          return
        }

        // If the EPUB has empty navigation (e.g. blank EPUB 3 nav.xhtml), build a
        // usable fallback Contents list from valid readable spine entries in order.
        epubBook.loaded.navigation
          .then((navigation) => {
            if (cancelled) {
              return
            }
            const parsedToc = navigation.toc ?? []
            if (parsedToc.length > 0) {
              setTocItems(parsedToc)
              return
            }
            const fallbackToc: NavItem[] = validReadableSections.map(
              (sec, orderIdx) => {
                const rawHref = sec.href ?? ''
                const pageMatch = rawHref.match(/page[_-]?(\d+)\.(?:x?html)$/i)
                const label = pageMatch
                  ? `Page ${Number(pageMatch[1]) + 1}`
                  : `Section ${orderIdx + 1}`
                return {
                  id: `fallback-${sec.index}`,
                  href: rawHref,
                  label,
                  subitems: [],
                }
              },
            )
            setTocItems(fallbackToc)
          })
          .catch(() => {
            // Non-fatal: still show usable fallback TOC when navigation fails to parse.
            if (!cancelled) {
              setTocItems(
                validReadableSections.map((sec, orderIdx) => ({
                  id: `fallback-${sec.index}`,
                  href: sec.href ?? '',
                  label: `Section ${orderIdx + 1}`,
                  subitems: [],
                })),
              )
            }
          })

        // Wait a frame so themes/fonts settle before the initial paginated calculation.
        await waitForLayoutSettle()
        if (cancelled) {
          return
        }

        if (!initialCfi) {
          console.debug('[InkWhisper:progress] restore:start', {
            bookId: activeBookId,
            mode: 'fresh',
          })
          suppressSaveCountRef.current += 1
          let displayed = false
          try {
            const maxStartAttempts = Math.min(validReadableSections.length, 5)
            for (let i = 0; i < maxStartAttempts; i += 1) {
              const candidate = validReadableSections[i]
              try {
                await rendition.display(candidate.index)
                await waitForLayoutSettle()
                displayed = true
                break
              } catch (err) {
                console.warn(
                  '[InkWhisper:epub] Failed to display candidate start section; trying next',
                  {
                    bookId: activeBookId,
                    index: candidate.index,
                    href: candidate.href,
                    error: err instanceof Error ? err.message : 'unknown',
                  },
                )
              }
            }
            if (!displayed) {
              throw new Error('Could not display any readable chapter in this EPUB.')
            }
          } finally {
            suppressSaveCountRef.current = Math.max(
              0,
              suppressSaveCountRef.current - 1,
            )
          }
          if (cancelled) {
            return
          }
          restorationStateRef.current = 'ready'
          const startCfi = latestObservedCfi ?? getCurrentRenditionCfi(rendition)
          if (startCfi) {
            applyRestoredDisplayState(
              startCfi,
              latestObservedChapter,
              latestObservedPercent ?? 0,
              latestObservedAtEnd,
            )
          }
          console.debug('[InkWhisper:progress] restore:complete', {
            bookId: activeBookId,
            mode: 'fresh',
            cfi: startCfi,
          })
          setIsReadyToRead(true)

          await epubBook.locations.generate(1024)
          if (cancelled) {
            return
          }
          locationsReadyRef.current = true
          if (currentCfiRef.current) {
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
          }
          return
        }

        restorationStateRef.current = 'restoring'
        console.debug('[InkWhisper:progress] restore:start', {
          bookId: activeBookId,
          mode: 'saved_cfi',
          targetCfi: initialCfi,
          targetPercent: initialProgressPercent,
        })

        let restored = false
        let lastResult: {
          matched: boolean
          actualCfi: string | null
          actualPercent: number | null
          threw: boolean
        } = { matched: false, actualCfi: null, actualPercent: null, threw: false }

        for (let attempt = 1; attempt <= MAX_RESTORE_ATTEMPTS; attempt += 1) {
          if (cancelled || userNavigatedRef.current) {
            return
          }
          lastResult = await attemptDisplayTarget(
            initialCfi,
            `pre_locations_${attempt}`,
            attempt === 1 ? 0 : 80 * attempt,
          )
          if (lastResult.matched) {
            restored = true
            break
          }
        }

        if (cancelled) {
          return
        }

        if (restored && lastResult.actualCfi) {
          restorationStateRef.current = 'ready'
          applyRestoredDisplayState(
            lastResult.actualCfi,
            latestObservedChapter ?? initialChapterHref,
            lastResult.actualPercent ?? initialProgressPercent,
            latestObservedAtEnd,
          )
          console.debug('[InkWhisper:progress] restore:complete', {
            bookId: activeBookId,
            phase: 'pre_locations',
            targetCfi: initialCfi,
            actualCfi: lastResult.actualCfi,
            progressPercent: currentPercentRef.current,
          })
        }

        // Make reader visible once initial display attempt completes.
        setIsReadyToRead(true)

        await epubBook.locations.generate(1024)
        if (cancelled) {
          return
        }
        locationsReadyRef.current = true

        console.debug('[InkWhisper:progress] locations:ready', {
          bookId: activeBookId,
          cfi: currentCfiRef.current,
          restorationState: restorationStateRef.current,
          userNavigated: userNavigatedRef.current,
          totalLocations: epubBook.locations.length(),
        })

        // If the user already started turning pages, compute exact progress for their position.
        // Preserve 100% when the reader is already at the end of the book so locations.generate
        // finishing later never downgrades 100% back to 99.x%.
        if (userNavigatedRef.current) {
          if (currentCfiRef.current) {
            const accuratePercent = latestObservedAtEnd
              ? 100
              : clampPercent(
                  epubBook.locations.percentageFromCfi(currentCfiRef.current) * 100,
                )
            currentPercentRef.current = accuratePercent
            setProgressPercent(accuratePercent)
            if (latestObservedAtEnd) {
              setIsBookAtEnd(true)
              scheduleSave({
                cfi: currentCfiRef.current,
                chapter_href: currentChapterRef.current,
                progress_percent: 100,
              })
            }
          }
          return
        }

        // Re-verify pre-locations match now that exact percentage locations exist.
        if (restored && currentCfiRef.current) {
          const isAtBookEnd = latestObservedAtEnd || initialProgressPercent >= 100
          const accuratePercent = isAtBookEnd
            ? 100
            : clampPercent(
                epubBook.locations.percentageFromCfi(currentCfiRef.current) * 100,
              )
          const stillNear = isCfiNearTarget(currentCfiRef.current, initialCfi, {
            actualPercent: accuratePercent,
            targetPercent: initialProgressPercent,
            locationsReady: true,
          })
          if (stillNear) {
            currentPercentRef.current = accuratePercent
            setProgressPercent(accuratePercent)
            if (isAtBookEnd) {
              setIsBookAtEnd(true)
            }
            return
          }
          console.debug('[InkWhisper:progress] restore:drift_after_locations', {
            bookId: activeBookId,
            targetCfi: initialCfi,
            actualCfi: currentCfiRef.current,
            targetPercent: initialProgressPercent,
            actualPercent: accuratePercent,
          })
          restorationStateRef.current = 'restoring'
          restored = false
        }

        // Final attempt with locations ready before falling back.
        const finalAttempt = await attemptDisplayTarget(
          initialCfi,
          'post_locations_final',
          120,
        )
        if (cancelled || userNavigatedRef.current) {
          return
        }

        if (finalAttempt.matched && finalAttempt.actualCfi) {
          restorationStateRef.current = 'ready'
          applyRestoredDisplayState(
            finalAttempt.actualCfi,
            latestObservedChapter ?? initialChapterHref,
            finalAttempt.actualPercent ?? initialProgressPercent,
            latestObservedAtEnd,
          )
          console.debug('[InkWhisper:progress] restore:complete', {
            bookId: activeBookId,
            phase: 'post_locations',
            targetCfi: initialCfi,
            actualCfi: finalAttempt.actualCfi,
            progressPercent: currentPercentRef.current,
          })
          return
        }

        // Validated display-only fallback using saved percentage; DB progress stays untouched.
        let fallbackCfiUsed: string | null = null
        if (initialProgressPercent > 0 && epubBook.locations.length() > 0) {
          const candidateCfi = epubBook.locations.cfiFromPercentage(
            Math.min(0.999, Math.max(0, initialProgressPercent / 100)),
          )
          if (candidateCfi) {
            const candidatePercent = clampPercent(
              epubBook.locations.percentageFromCfi(candidateCfi) * 100,
            )
            if (
              Math.abs(candidatePercent - initialProgressPercent) <=
              MAX_FALLBACK_PERCENT_DELTA
            ) {
              suppressSaveCountRef.current += 1
              try {
                await rendition.display(candidateCfi)
                await waitForLayoutSettle(60)
                fallbackCfiUsed = candidateCfi
              } catch {
                fallbackCfiUsed = null
              } finally {
                suppressSaveCountRef.current = Math.max(
                  0,
                  suppressSaveCountRef.current - 1,
                )
              }
            }
          }
        }

        if (cancelled || userNavigatedRef.current) {
          return
        }

        // Keep saved target intact in DB and UI until user explicitly navigates.
        restorationStateRef.current = 'failed'
        currentCfiRef.current = initialCfi
        currentChapterRef.current = initialChapterHref
        currentPercentRef.current = initialProgressPercent
        setCurrentCfi(initialCfi)
        setChapterHref(initialChapterHref)
        setProgressPercent(initialProgressPercent)

        console.debug('[InkWhisper:progress] restore:failed', {
          bookId: activeBookId,
          targetCfi: initialCfi,
          targetPercent: initialProgressPercent,
          lastActualCfi: finalAttempt.actualCfi,
          lastActualPercent: finalAttempt.actualPercent,
          fallbackCfiUsed,
          dbPreserved: true,
        })
      } catch (error: unknown) {
        if (!cancelled) {
          if (initialCfi) {
            restorationStateRef.current = 'failed'
          }
          console.debug('[InkWhisper:progress] restore:fatal_error', {
            bookId: activeBookId,
            error: error instanceof Error ? error.message : 'unknown',
          })
          setRenderError('Could not render this EPUB file.')
        }
      }
    }

    void initializeReader()

    return () => {
      cancelled = true
      rendition.off('relocated', handleRelocated)
      rendition.off('keyup', handleKeyUp)
      rendition.off('selected', handleTextSelected)
      epubBook.destroy()
      epubBookRef.current = null
      renditionRef.current = null
      locationsReadyRef.current = false
      restorationStateRef.current = 'idle'
    }
  }, [loadState, scheduleSave, invalidateRecapAudio, markUserNavigation])

  // Apply theme changes in place without stale epubjs stylesheet ordering or moving CFI.
  useEffect(() => {
    const rendition = renditionRef.current
    if (!rendition || lastAppliedThemeRef.current === theme) {
      return
    }
    lastAppliedThemeRef.current = theme
    clearReaderThemeStylesheets(rendition)
    rendition.themes.select(theme)
  }, [theme])

  // Apply font-size changes while preserving the exact current EPUB CFI location.
  useEffect(() => {
    const rendition = renditionRef.current
    if (!rendition || lastAppliedFontSizeRef.current === fontSize) {
      return
    }
    lastAppliedFontSizeRef.current = fontSize
    rendition.themes.fontSize(`${fontSize}%`)
    if (restorationStateRef.current !== 'ready') {
      return
    }
    const anchorCfi = currentCfiRef.current
    if (anchorCfi) {
      suppressSaveCountRef.current += 1
      void rendition
        .display(anchorCfi)
        .then(() => waitForLayoutSettle())
        .finally(() => {
          suppressSaveCountRef.current = Math.max(
            0,
            suppressSaveCountRef.current - 1,
          )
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
        markUserNavigation('window_arrow_left')
        void renditionRef.current.prev()
      } else if (event.key === 'ArrowRight') {
        event.preventDefault()
        markUserNavigation('window_arrow_right')
        void renditionRef.current.next()
      } else if (event.key === 'Escape') {
        if (chatOpen) {
          setChatOpen(false)
        } else if (recapOpen) {
          handleCloseRecap()
        } else if (tocOpen) {
          setTocOpen(false)
        }
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [loadState.status, tocOpen, recapOpen, chatOpen, markUserNavigation, handleCloseRecap])

  useEffect(() => {
    return () => {
      recapAbortRef.current?.abort()
      audioAbortRef.current?.abort()
      fullRecapInFlightRef.current = false
      fullAudioInFlightRef.current = false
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
    markUserNavigation('button_prev')
    void renditionRef.current?.prev()
  }

  const handleNextPage = () => {
    markUserNavigation('button_next')
    void renditionRef.current?.next()
  }

  const handleSelectChapter = (href: string) => {
    markUserNavigation('toc_select')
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

  const handleToggleChat = () => {
    setChatOpen((open) => {
      const next = !open
      if (next) {
        handleCloseRecap()
        if (window.innerWidth < 900) {
          setTocOpen(false)
        }
      }
      return next
    })
  }

  const saveProgressBeforeChat = useCallback(async () => {
    if (!bookId) {
      return
    }
    const cfi = currentCfiRef.current
    if (!cfi) {
      return
    }
    // Preserve saved DB position if reader restoration did not succeed.
    if (
      restorationStateRef.current !== 'ready' &&
      savedTargetRef.current?.cfi
    ) {
      return
    }
    if (saveTimerRef.current !== null) {
      window.clearTimeout(saveTimerRef.current)
      saveTimerRef.current = null
    }
    pendingPayloadRef.current = null
    await commitSave({
      cfi,
      chapter_href: currentChapterRef.current,
      progress_percent: currentPercentRef.current,
    })
  }, [bookId, commitSave])

  const handleRequestRecap = async () => {
    if (!bookId) {
      return
    }
    setChatOpen(false)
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

    // If restoration did not succeed and we already have a saved target, preserve DB state.
    if (
      restorationStateRef.current !== 'ready' &&
      savedTargetRef.current?.cfi
    ) {
      console.debug('[InkWhisper:progress] save:skipped', {
        bookId,
        reason: 'recap_restoration_not_ready',
        restorationState: restorationStateRef.current,
        savedCfi: savedTargetRef.current.cfi,
      })
    } else {
      // Cancel any debounced save and persist the latest position before requesting recap.
      if (saveTimerRef.current !== null) {
        window.clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      pendingPayloadRef.current = null

      setRecapState({ status: 'saving_location' })

      try {
        await commitSave({
          cfi,
          chapter_href: currentChapterRef.current,
          progress_percent: currentPercentRef.current,
        })
        if (!mountedRef.current || controller.signal.aborted) {
          return
        }
      } catch (error: unknown) {
        if (!mountedRef.current || controller.signal.aborted) {
          return
        }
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
    setChatOpen(false)
    // Reopen an already-loaded full-book recap without hitting the backend again.
    if (fullRecapState.status === 'ready' && !fullRecapInFlightRef.current) {
      setRecapMode('full')
      setRecapOpen(true)
      return
    }
    // Prevent duplicate concurrent requests from rapid double-clicks.
    if (fullRecapInFlightRef.current) {
      setRecapMode('full')
      setRecapOpen(true)
      return
    }

    fullRecapInFlightRef.current = true
    recapAbortRef.current?.abort()
    const controller = new AbortController()
    recapAbortRef.current = controller
    let timedOut = false
    const timeoutId = window.setTimeout(() => {
      timedOut = true
      controller.abort()
    }, FULL_RECAP_TIMEOUT_MS)

    setRecapMode('full')
    setRecapOpen(true)

    try {
      const cfi = currentCfiRef.current
      if (!cfi) {
        setFullRecapState({
          status: 'error',
          message: 'Reading position is not ready yet. Please open the final page first.',
        })
        return
      }

      if (
        restorationStateRef.current !== 'ready' &&
        savedTargetRef.current?.cfi
      ) {
        console.debug('[InkWhisper:progress] save:skipped', {
          bookId,
          reason: 'full_recap_restoration_not_ready',
          restorationState: restorationStateRef.current,
          savedCfi: savedTargetRef.current.cfi,
        })
      } else {
        if (saveTimerRef.current !== null) {
          window.clearTimeout(saveTimerRef.current)
          saveTimerRef.current = null
        }
        pendingPayloadRef.current = null

        setFullRecapState({ status: 'saving_location' })

        try {
          await commitSave({
            cfi,
            chapter_href: currentChapterRef.current,
            progress_percent: currentPercentRef.current,
          })
          if (!mountedRef.current || controller.signal.aborted) {
            if (timedOut && mountedRef.current) {
              console.debug('[InkWhisper:fullAudio] text_recap:timeout', {
                bookId,
                timeoutOrigin: 'client_abort_save_location',
                timeoutMs: FULL_RECAP_TIMEOUT_MS,
              })
              setFullRecapState({
                status: 'error',
                message: 'Full-book recap request timed out while confirming your reading position. Please retry.',
              })
            }
            return
          }
        } catch (error: unknown) {
          if (!mountedRef.current || controller.signal.aborted) {
            if (timedOut && mountedRef.current) {
              console.debug('[InkWhisper:fullAudio] text_recap:timeout', {
                bookId,
                timeoutOrigin: 'client_abort_save_location',
                timeoutMs: FULL_RECAP_TIMEOUT_MS,
              })
              setFullRecapState({
                status: 'error',
                message: 'Full-book recap request timed out while confirming your reading position. Please retry.',
              })
            }
            return
          }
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
      }

      setFullRecapElapsedSec(0)
      setFullRecapState({ status: 'generating' })
      const recapStartedAt = nowMs()
      console.debug('[InkWhisper:fullAudio] text_recap:start', { bookId })
      try {
        const data = await generateFullBookRecap(bookId, controller.signal)
        if (!mountedRef.current || controller.signal.aborted) {
          return
        }
        console.debug('[InkWhisper:fullAudio] text_recap:ok', {
          bookId,
          elapsedMs: elapsedMsSince(recapStartedAt),
          cached: data.cached,
          chaptersIncluded: data.chapters_included,
          chunkCount: data.chunk_count,
          narrationChars: data.narration_text.length,
        })
        setFullRecapState({ status: 'ready', data })
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return
        }
        if (timedOut) {
          console.debug('[InkWhisper:fullAudio] text_recap:timeout', {
            bookId,
            timeoutOrigin: 'client_abort_full_recap',
            timeoutMs: FULL_RECAP_TIMEOUT_MS,
            elapsedMs: elapsedMsSince(recapStartedAt),
          })
          setFullRecapState({
            status: 'error',
            message: 'Full-book recap generation took too long and timed out. Please retry — any completed recap will load instantly from cache.',
          })
          return
        }
        if (
          controller.signal.aborted ||
          (error instanceof DOMException && error.name === 'AbortError')
        ) {
          return
        }
        console.debug('[InkWhisper:fullAudio] text_recap:error', {
          bookId,
          timeoutOrigin:
            error instanceof ApiError && error.status === 504
              ? 'backend_or_gateway_504'
              : null,
          elapsedMs: elapsedMsSince(recapStartedAt),
          status: error instanceof ApiError ? error.status : null,
          error: error instanceof Error ? error.name : 'unknown',
        })
        setFullRecapState({
          status: 'error',
          message:
            error instanceof Error
              ? error.message
              : 'Failed to generate full-book recap.',
        })
      }
    } finally {
      window.clearTimeout(timeoutId)
      fullRecapInFlightRef.current = false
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
      console.debug('[InkWhisper:fullAudio] request:skipped', { reason: 'missing_book_id' })
      return
    }
    const cfi = currentCfiRef.current
    if (!cfi) {
      console.debug('[InkWhisper:fullAudio] request:skipped', { bookId, reason: 'missing_cfi' })
      return
    }
    const recapKey = `full:${bookId}:${data.generated_at}`

    if (
      fullAudioInFlightRef.current ||
      (recapAudioState.status === 'loading' &&
        recapAudioState.recapKey === recapKey)
    ) {
      console.debug('[InkWhisper:fullAudio] request:skipped', {
        bookId,
        reason: 'already_loading',
      })
      return
    }

    if (
      !forceRefresh &&
      recapAudioState.status === 'ready' &&
      recapAudioState.recapKey === recapKey &&
      !isAudioUrlExpired(recapAudioState.expiresAt)
    ) {
      console.debug('[InkWhisper:fullAudio] request:reused_client_url', {
        bookId,
        expiresAt: recapAudioState.expiresAt,
      })
      const player = audioElementRef.current
      if (player) {
        player.currentTime = 0
        void player.play().catch((error: unknown) => {
          console.debug('[InkWhisper:fullAudio] player:play_rejected', {
            bookId,
            error: error instanceof Error ? error.name : 'unknown',
          })
        })
      }
      return
    }

    invalidateRecapAudio()
    if (!forceRefresh) {
      refreshedSignedUrlKeyRef.current = null
    }

    fullAudioInFlightRef.current = true
    const controller = new AbortController()
    audioAbortRef.current = controller
    let timedOut = false
    const timeoutId = window.setTimeout(() => {
      timedOut = true
      controller.abort()
    }, FULL_AUDIO_TIMEOUT_MS)
    const startedAt = nowMs()
    setFullAudioElapsedSec(0)
    setRecapAudioState({ status: 'loading', recapKey })
    console.debug('[InkWhisper:fullAudio] request:start', {
      bookId,
      forceRefresh,
      textChars: data.narration_text.length,
    })

    try {
      const result = await generateFullBookRecapAudio(
        bookId,
        { text: data.narration_text, cfi },
        controller.signal,
      )
      if (!mountedRef.current || controller.signal.aborted) {
        console.debug('[InkWhisper:fullAudio] request:ignored_after_abort', {
          bookId,
          elapsedMs: elapsedMsSince(startedAt),
        })
        return
      }
      console.debug('[InkWhisper:fullAudio] request:ok', {
        bookId,
        elapsedMs: elapsedMsSince(startedAt),
        cached: result.cached,
        contentType: result.content_type,
        sizeBytes: result.size_bytes,
        expiresIn: result.expires_in,
        expiresAt: result.expires_at,
        url: summarizeAudioUrl(result.audio_url),
      })
      setRecapAudioState({
        status: 'ready',
        recapKey,
        audioUrl: result.audio_url,
        isObjectUrl: false,
        expiresAt: result.expires_at,
      })
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return
      }
      if (timedOut) {
        console.debug('[InkWhisper:fullAudio] request:timeout', {
          bookId,
          elapsedMs: elapsedMsSince(startedAt),
        })
        setRecapAudioState({
          status: 'error',
          recapKey,
          message: 'Full-book audio generation timed out. Please retry.',
        })
        return
      }
      if (
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        console.debug('[InkWhisper:fullAudio] request:aborted', {
          bookId,
          elapsedMs: elapsedMsSince(startedAt),
        })
        return
      }
      console.debug('[InkWhisper:fullAudio] request:error', {
        bookId,
        elapsedMs: elapsedMsSince(startedAt),
        status: error instanceof ApiError ? error.status : null,
        error: error instanceof Error ? error.name : 'unknown',
      })
      setRecapAudioState({
        status: 'error',
        recapKey,
        message:
          error instanceof Error
            ? error.message
            : 'Failed to load full-book voice recap.',
      })
    } finally {
      window.clearTimeout(timeoutId)
      fullAudioInFlightRef.current = false
      if (audioAbortRef.current === controller) {
        audioAbortRef.current = null
      }
    }
  }

  const handleFullAudioPlaybackError = (
    data: FullBookRecapResponse,
    audio: HTMLAudioElement,
  ) => {
    const recapKey = `full:${bookId}:${data.generated_at}`
    const currentExpiresAt =
      recapAudioState.status === 'ready' && recapAudioState.recapKey === recapKey
        ? recapAudioState.expiresAt
        : null
    const urlExpired = isAudioUrlExpired(currentExpiresAt)
    const shouldAutoRefresh =
      urlExpired && refreshedSignedUrlKeyRef.current !== recapKey

    console.debug('[InkWhisper:fullAudio] player:error', {
      bookId,
      mediaError: describeMediaError(audio),
      urlExpired,
      willAutoRefresh: shouldAutoRefresh,
    })

    // Only auto-refresh a signed URL once when the link has actually expired.
    if (shouldAutoRefresh) {
      refreshedSignedUrlKeyRef.current = recapKey
      void handleListenToFullRecap(data, true)
      return
    }
    invalidateRecapAudio()
    setRecapAudioState({
      status: 'error',
      recapKey,
      message: urlExpired
        ? 'The audio playback link expired. Click Retry audio to fetch a fresh link.'
        : 'Audio playback failed. Click Retry audio to try loading it again.',
    })
  }

  const handleRequestFullAudio = () => {
    if (fullRecapState.status === 'ready') {
      void handleListenToFullRecap(fullRecapState.data)
    }
  }

  const handleReportFullAudioError = (audio: HTMLAudioElement) => {
    if (fullRecapState.status === 'ready') {
      handleFullAudioPlaybackError(fullRecapState.data, audio)
    }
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
  const activeTocKey = findActiveTocKey(tocItems, chapterHref)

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
          <div className="reader-toolbar-left">
            <Link to="/" className="reader-back-link">
              <IconArrowLeft size={16} />
              <span className="reader-label-desktop">Library</span>
            </Link>
          </div>
        </header>
        <div className="reader-state" aria-live="polite">
          <span className="spinner reader-state-spinner" aria-hidden="true" />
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
          <div className="reader-toolbar-left">
            <Link to="/" className="reader-back-link">
              <IconArrowLeft size={16} />
              <span className="reader-label-desktop">Library</span>
            </Link>
          </div>
        </header>
        <div className="reader-state" role="alert">
          <h1>Book not found</h1>
          <p>{loadState.message}</p>
          <Link to="/" className="reader-btn reader-btn-primary">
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
          <div className="reader-toolbar-left">
            <Link to="/" className="reader-back-link">
              <IconArrowLeft size={16} />
              <span className="reader-label-desktop">Library</span>
            </Link>
          </div>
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
            aria-label="Back to library"
          >
            <IconArrowLeft size={16} />
            <span className="reader-label-desktop">Library</span>
          </Link>
          <button
            type="button"
            className={`reader-btn reader-btn-quiet ${tocOpen ? 'is-active' : ''}`}
            onClick={() => {
              setSettingsOpen(false)
              setTocOpen((open) => !open)
            }}
            aria-expanded={tocOpen}
            aria-controls="reader-toc-drawer"
            aria-label="Table of contents"
          >
            <IconList size={16} />
            <span className="reader-label-desktop">Contents</span>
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
          <div className="reader-settings-wrap" ref={settingsWrapRef}>
            <button
              type="button"
              className={`reader-btn reader-btn-quiet ${settingsOpen ? 'is-active' : ''}`}
              onClick={() => setSettingsOpen((open) => !open)}
              aria-expanded={settingsOpen}
              aria-haspopup="dialog"
              aria-label="Reading appearance settings"
              title="Appearance"
            >
              <IconSliders size={16} />
              <span className="reader-label-desktop">Display</span>
            </button>

            {settingsOpen && (
              <div
                className="reader-popover"
                role="dialog"
                aria-label="Display settings"
              >
                <div className="reader-popover-group">
                  <span className="reader-popover-label">Text size</span>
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
                </div>

                <div className="reader-popover-group">
                  <span className="reader-popover-label">Paper tone</span>
                  <div className="reader-theme-switch" role="group" aria-label="Theme">
                    <button
                      type="button"
                      className={`reader-theme-opt ${theme === 'light' ? 'is-active' : ''}`}
                      onClick={() => {
                        if (theme !== 'light') {
                          handleToggleTheme()
                        }
                      }}
                      aria-pressed={theme === 'light'}
                    >
                      <IconSun size={14} />
                      <span>Paper</span>
                    </button>
                    <button
                      type="button"
                      className={`reader-theme-opt ${theme === 'dark' ? 'is-active' : ''}`}
                      onClick={() => {
                        if (theme !== 'dark') {
                          handleToggleTheme()
                        }
                      }}
                      aria-pressed={theme === 'dark'}
                    >
                      <IconMoon size={14} />
                      <span>Night</span>
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>

          <button
            type="button"
            className={`reader-btn reader-btn-primary ${chatOpen ? 'is-active' : ''}`}
            onClick={() => {
              setSettingsOpen(false)
              setRecapOpen(false)
              handleToggleChat()
            }}
            disabled={!isReadyToRead}
            aria-expanded={chatOpen}
            aria-label="Book Companion"
            title="Book Companion"
          >
            <IconMessage size={16} />
            <span className="reader-label-recap">Companion</span>
          </button>
        </div>
      </header>

      <div className="reader-body">
        {(tocOpen || recapOpen) && (
          <div
            className="reader-mobile-backdrop"
            aria-hidden="true"
            onClick={() => {
              setTocOpen(false)
              if (recapOpen) {
                handleCloseRecap()
              }
            }}
          />
        )}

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
                <IconX size={17} />
              </button>
            </div>
            <div className="toc-scroll" ref={tocScrollRef}>
              {tocItems.length > 0 ? (
                <TocList
                  items={tocItems}
                  activeKey={activeTocKey}
                  onSelect={handleSelectChapter}
                />
              ) : (
                <p className="toc-empty">No table of contents available.</p>
              )}
            </div>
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
            <IconChevronLeft size={22} />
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
            <IconChevronRight size={22} />
          </button>

          {selectionPrompt && (
            <div
              className="selection-fab"
              role="region"
              aria-label="Selected passage action"
            >
              <button
                type="button"
                className="selection-fab-btn"
                onClick={() => {
                  setPendingPassage(selectionPrompt)
                  setSelectionPrompt(null)
                  setSettingsOpen(false)
                  setRecapOpen(false)
                  setChatOpen(true)
                }}
              >
                <IconMessage size={15} />
                <span>Ask InkWhisper</span>
              </button>
              <button
                type="button"
                className="selection-fab-close"
                onClick={() => setSelectionPrompt(null)}
                aria-label="Dismiss passage selection action"
              >
                <IconX size={14} />
              </button>
            </div>
          )}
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
                <IconX size={17} />
              </button>
            </div>

            {isBookCompleted && (
              <div className="recap-mode-tabs" role="tablist" aria-label="Recap scope">
                <button
                  type="button"
                  role="tab"
                  aria-selected={recapMode === 'partial'}
                  className={`recap-mode-tab ${recapMode === 'partial' ? 'is-active' : ''}`}
                  onClick={() => void handleRequestRecap()}
                  disabled={!isReadyToRead || isRecapBusy || isFullRecapBusy}
                >
                  So far
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={recapMode === 'full'}
                  className={`recap-mode-tab ${recapMode === 'full' ? 'is-active' : ''}`}
                  onClick={() => void handleRequestFullBookRecap()}
                  disabled={!isReadyToRead || isRecapBusy || isFullRecapBusy}
                >
                  Full book
                </button>
              </div>
            )}

            <div className="recap-content">
              {recapMode === 'full' ? (
                <>
                  {fullRecapState.status === 'saving_location' && (
                    <p className="recap-status">
                      <span className="spinner" aria-hidden="true" />
                      Confirming completion status…
                    </p>
                  )}

                  {fullRecapState.status === 'generating' && (
                    <p className="recap-status">
                      <span className="spinner" aria-hidden="true" />
                      Summarizing the complete book…
                      {fullRecapElapsedSec > 0 ? ` (${fullRecapElapsedSec}s)` : ''}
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
                          Complete book &middot;{' '}
                          <strong>{fullRecap.chapters_included}</strong>{' '}
                          {fullRecap.chapters_included === 1
                            ? 'chapter'
                            : 'chapters'}
                          {fullRecap.chunk_count > 1
                            ? ` · ${fullRecap.chunk_count} sections`
                            : ''}
                          {fullRecap.cached ? ' · Cached' : ''}
                        </p>

                        <RecapAudioPlayer
                          label="Voice recap"
                          audioUrl={hasReadyAudio ? recapAudioState.audioUrl : null}
                          isGenerating={isAudioLoading}
                          onAudioElementChange={handleAudioElementChange}
                          generatingText={
                            fullAudioElapsedSec > 0
                              ? `Preparing (${fullAudioElapsedSec}s)`
                              : 'Preparing…'
                          }
                          errorMessage={audioError}
                          disabled={!currentCfi}
                          preload="metadata"
                          ariaLabel="Full book voice recap player"
                          onRequestGenerate={handleRequestFullAudio}
                          onLoadStart={(event) => {
                            if (!hasReadyAudio) {
                              return
                            }
                            console.debug('[InkWhisper:fullAudio] player:loadstart', {
                              bookId,
                              networkState: event.currentTarget.networkState,
                              readyState: event.currentTarget.readyState,
                              url: summarizeAudioUrl(recapAudioState.audioUrl),
                            })
                          }}
                          onLoadedMetadata={(event) => {
                            console.debug('[InkWhisper:fullAudio] player:loadedmetadata', {
                              bookId,
                              duration: Number.isFinite(event.currentTarget.duration)
                                ? event.currentTarget.duration
                                : null,
                              readyState: event.currentTarget.readyState,
                            })
                          }}
                          onCanPlay={(event) => {
                            console.debug('[InkWhisper:fullAudio] player:canplay', {
                              bookId,
                              readyState: event.currentTarget.readyState,
                            })
                          }}
                          onWaiting={(event) => {
                            console.debug('[InkWhisper:fullAudio] player:waiting', {
                              bookId,
                              networkState: event.currentTarget.networkState,
                              readyState: event.currentTarget.readyState,
                            })
                          }}
                          onStalled={(event) => {
                            console.debug('[InkWhisper:fullAudio] player:stalled', {
                              bookId,
                              networkState: event.currentTarget.networkState,
                              readyState: event.currentTarget.readyState,
                            })
                          }}
                          onPlaying={() => {
                            console.debug('[InkWhisper:fullAudio] player:playing', { bookId })
                          }}
                          onEnded={() => {
                            console.debug('[InkWhisper:fullAudio] player:ended', { bookId })
                          }}
                          onError={(event) =>
                            handleReportFullAudioError(event.currentTarget)
                          }
                        />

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
                      <span className="spinner" aria-hidden="true" />
                      Saving your current reading position…
                    </p>
                  )}

                  {recapState.status === 'generating' && (
                    <p className="recap-status">
                      <span className="spinner" aria-hidden="true" />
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
                          Through{' '}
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

                        <RecapAudioPlayer
                          label="Voice recap"
                          audioUrl={hasReadyAudio ? recapAudioState.audioUrl : null}
                          isGenerating={isAudioLoading}
                          onAudioElementChange={handleAudioElementChange}
                          generatingText="Preparing…"
                          errorMessage={audioError}
                          staleNotice={
                            positionChanged
                              ? 'Reading position changed. Generate a fresh recap for updated audio.'
                              : null
                          }
                          ariaLabel="Voice recap player"
                          onRequestGenerate={() => void handleListenToRecap(activeRecap)}
                        />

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

        {chatOpen && (
          <BookChatDrawer
            bookId={book.id}
            bookTitle={book.title}
            bookLanguage={bookLanguageOverride || book.language || book.detected_language || 'en-IN'}
            currentCfi={currentCfi}
            isCompleted={isBookCompleted}
            progressPercent={progressPercent}
            isReadyToRead={isReadyToRead}
            pendingPassage={pendingPassage}
            onClearPendingPassage={() => setPendingPassage(null)}
            onBookLanguageUpdated={(lang) => setBookLanguageOverride(lang)}
            onSaveProgressBeforeChat={saveProgressBeforeChat}
            onClose={() => setChatOpen(false)}
          />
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
