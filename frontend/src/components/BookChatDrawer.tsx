import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  authenticatedFetch,
  clearChatHistory,
  FALLBACK_SUPPORTED_LANGUAGES,
  fetchChatHistory,
  fetchSupportedLanguages,
  generateFullBookRecap,
  generateFullBookRecapAudio,
  generateRecap,
  generateRecapAudio,
  sendChatMessage,
  updateBookLanguage,
  updateChatPreferences,
  type ChatMessage,
  type ChatSourceReference,
  type PassageAction,
  type PassageContext,
  type SupportedLanguage,
} from '../services/books'
import { getLanguageBadge } from '../lib/languages'
import { IconBookmark, IconBookOpen, IconHeadphones, IconMic, IconX } from './Icons'
import { LanguageSelector } from './LanguageSelector'
import { RecapAudioPlayer } from './RecapAudioPlayer'
import { VoiceModePanel } from './VoiceModePanel'
import './BookChatDrawer.css'

const STARTER_QUESTIONS = [
  "Summarize what I've read so far.",
  'Explain the main characters.',
  'What is happening in the current chapter?',
  'Explain the recent events.',
]

const CHAT_REQUEST_TIMEOUT_MS = 90_000
const RECAP_REQUEST_TIMEOUT_MS = 180_000
const MAX_QUESTION_LENGTH = 2000

const PASSAGE_ACTION_PROMPTS: Record<Exclude<PassageAction, 'custom'>, string> = {
  explain: 'Explain this passage clearly.',
  translate: 'Translate this passage into the selected language.',
  clarify: 'Clarify the characters, references, or difficult language in this passage.',
}

interface CardAudioState {
  status: 'idle' | 'loading' | 'ready' | 'error'
  audioUrl: string | null
  isObjectUrl: boolean
  autoPlay: boolean
  error: string | null
  elapsedSec: number
}

interface BookChatDrawerProps {
  bookId: string
  bookTitle: string
  bookLanguage?: string | null
  currentCfi: string | null
  isCompleted: boolean
  progressPercent?: number
  isReadyToRead: boolean
  pendingPassage?: PassageContext | null
  onClearPendingPassage?: () => void
  onBookLanguageUpdated?: (language: string) => void
  onSaveProgressBeforeChat: () => Promise<void>
  onClose: () => void
}

function SourceList({ sources }: { sources: ChatSourceReference[] }) {
  const [expanded, setExpanded] = useState(false)
  if (sources.length === 0) {
    return null
  }

  const uniqueLabels: string[] = []
  for (const src of sources) {
    const label = src.chapter_title?.trim() || src.chapter_href
    if (!uniqueLabels.includes(label)) {
      uniqueLabels.push(label)
    }
  }

  return (
    <div className="chat-sources">
      <button
        type="button"
        className="chat-sources-toggle"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
      >
        {expanded ? 'Hide references' : `Sources (${uniqueLabels.length})`}
      </button>
      {expanded && (
        <ul className="chat-sources-list">
          {sources.map((src) => (
            <li
              key={`${src.spine_index}-${src.chunk_index}`}
              className="chat-source-item"
            >
              <span className="chat-source-chapter">
                {src.chapter_title?.trim() || src.chapter_href}
              </span>
              <p className="chat-source-excerpt">{src.excerpt}</p>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value.filter((item): item is string => typeof item === 'string' && Boolean(item.trim()))
}

function asPassageMeta(meta: Record<string, unknown> | null | undefined): PassageContext | null {
  if (!meta || typeof meta !== 'object') {
    return null
  }
  const raw = meta.passage
  if (!raw || typeof raw !== 'object') {
    return null
  }
  const obj = raw as Record<string, unknown>
  if (typeof obj.text !== 'string' || !obj.text.trim()) {
    return null
  }
  const action =
    obj.action === 'explain' ||
    obj.action === 'translate' ||
    obj.action === 'clarify' ||
    obj.action === 'custom'
      ? obj.action
      : 'custom'
  return {
    text: obj.text,
    action,
    chapter_href: typeof obj.chapter_href === 'string' ? obj.chapter_href : null,
    cfi: typeof obj.cfi === 'string' ? obj.cfi : null,
  }
}

export function BookChatDrawer({
  bookId,
  bookTitle,
  bookLanguage: initialBookLanguage,
  currentCfi,
  isCompleted,
  progressPercent = 0,
  isReadyToRead,
  pendingPassage = null,
  onClearPendingPassage,
  onBookLanguageUpdated,
  onSaveProgressBeforeChat,
  onClose,
}: BookChatDrawerProps) {
  const [languages, setLanguages] = useState<SupportedLanguage[]>(
    FALLBACK_SUPPORTED_LANGUAGES,
  )
  const [bookLanguage, setBookLanguage] = useState(
    initialBookLanguage || 'en-IN',
  )
  const [responseLanguage, setResponseLanguage] = useState(
    initialBookLanguage || 'en-IN',
  )
  const [editingBookLang, setEditingBookLang] = useState(false)
  const [savingLang, setSavingLang] = useState(false)

  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [historyLoading, setHistoryLoading] = useState(true)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [backendCompleted, setBackendCompleted] = useState(isCompleted)
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [generatingRecap, setGeneratingRecap] = useState<'partial' | 'full' | null>(null)
  const [elapsedSec, setElapsedSec] = useState(0)
  const [sendError, setSendError] = useState<{
    message: string
    question: string
  } | null>(null)
  const [confirmClear, setConfirmClear] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [cardAudio, setCardAudio] = useState<Record<string, CardAudioState>>({})
  const [voiceOpen, setVoiceOpen] = useState(false)

  const sendingRef = useRef(false)
  const audioInFlightRef = useRef<Set<string>>(new Set())
  const audioObjectUrlsRef = useRef<Map<string, string>>(new Map())
  const sendAbortRef = useRef<AbortController | null>(null)
  const recapAbortRef = useRef<AbortController | null>(null)
  const scrollEndRef = useRef<HTMLDivElement | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    const urlsRef = audioObjectUrlsRef
    const inFlightRef = audioInFlightRef
    return () => {
      mountedRef.current = false
      sendAbortRef.current?.abort()
      recapAbortRef.current?.abort()
      inFlightRef.current.clear()
      for (const url of urlsRef.current.values()) {
        URL.revokeObjectURL(url)
      }
      urlsRef.current.clear()
    }
  }, [])

  const revokeCardObjectUrl = useCallback((messageId: string) => {
    const existing = audioObjectUrlsRef.current.get(messageId)
    if (existing) {
      URL.revokeObjectURL(existing)
      audioObjectUrlsRef.current.delete(messageId)
    }
  }, [])

  // Fetch supported languages registry from backend (falls back silently).
  useEffect(() => {
    const controller = new AbortController()
    fetchSupportedLanguages(controller.signal).then((list) => {
      if (mountedRef.current && list.length > 0) {
        setLanguages(list)
      }
    })
    return () => controller.abort()
  }, [])

  // Load persisted unified conversation history + language prefs.
  useEffect(() => {
    const controller = new AbortController()
    let active = true

    fetchChatHistory(bookId, controller.signal)
      .then((data) => {
        if (!active) {
          return
        }
        setMessages(data.messages)
        setBackendCompleted(data.is_completed)
        if (data.book_language) {
          setBookLanguage(data.book_language)
        }
        if (data.response_language) {
          setResponseLanguage(data.response_language)
        }
        setHistoryError(null)
        setHistoryLoading(false)
      })
      .catch((error: unknown) => {
        if (
          !active ||
          (error instanceof DOMException && error.name === 'AbortError')
        ) {
          return
        }
        setHistoryError(
          error instanceof Error
            ? error.message
            : 'Could not load companion conversation.',
        )
        setHistoryLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [bookId, loadAttempt])

  // Track elapsed seconds while generating chat or recap responses.
  const isBusy = sending || generatingRecap !== null
  useEffect(() => {
    if (!isBusy) {
      return
    }
    const timer = window.setInterval(() => {
      setElapsedSec((prev) => prev + 1)
    }, 1000)
    return () => {
      window.clearInterval(timer)
      setElapsedSec(0)
    }
  }, [isBusy])

  // Scroll to bottom when new messages or cards appear.
  useEffect(() => {
    scrollEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages.length, isBusy, historyLoading])

  // Focus composer when a passage is attached from the reader.
  useEffect(() => {
    if (pendingPassage) {
      textareaRef.current?.focus()
    }
  }, [pendingPassage])

  const handleChangeResponseLanguage = async (nextCode: string) => {
    setResponseLanguage(nextCode)
    setSavingLang(true)
    try {
      await updateChatPreferences(bookId, nextCode)
    } catch (error: unknown) {
      if (mountedRef.current) {
        setSendError({
          message:
            error instanceof Error
              ? error.message
              : 'Could not save response language preference.',
          question: '',
        })
      }
    } finally {
      if (mountedRef.current) {
        setSavingLang(false)
      }
    }
  }

  const handleChangeBookLanguage = async (nextCode: string) => {
    setSavingLang(true)
    try {
      const updated = await updateBookLanguage(bookId, nextCode)
      if (mountedRef.current) {
        const saved = updated.language || nextCode
        setBookLanguage(saved)
        setEditingBookLang(false)
        onBookLanguageUpdated?.(saved)
      }
    } catch (error: unknown) {
      if (mountedRef.current) {
        setSendError({
          message:
            error instanceof Error
              ? error.message
              : 'Could not update book language.',
          question: '',
        })
      }
    } finally {
      if (mountedRef.current) {
        setSavingLang(false)
      }
    }
  }

  const reloadHistoryQuietly = useCallback(async () => {
    try {
      const data = await fetchChatHistory(bookId)
      if (mountedRef.current) {
        setMessages(data.messages)
        setBackendCompleted(data.is_completed)
      }
    } catch {
      // Best-effort refresh; errors are already surfaced by the action that failed.
    }
  }, [bookId])

  const submitQuestion = useCallback(
    async (
      rawQuestion: string,
      passageOverride?: PassageContext | null,
    ) => {
      const question = rawQuestion.trim()
      if (!question || sendingRef.current || generatingRecap || !isReadyToRead) {
        return
      }
      if (question.length > MAX_QUESTION_LENGTH) {
        setSendError({
          message: `Please keep your question under ${MAX_QUESTION_LENGTH} characters.`,
          question,
        })
        return
      }

      const activePassage =
        passageOverride !== undefined ? passageOverride : pendingPassage

      sendingRef.current = true
      sendAbortRef.current?.abort()
      const controller = new AbortController()
      sendAbortRef.current = controller
      let timedOut = false
      const timeoutId = window.setTimeout(() => {
        timedOut = true
        controller.abort()
      }, CHAT_REQUEST_TIMEOUT_MS)

      setSendError(null)
      setConfirmClear(false)
      setElapsedSec(0)
      setSending(true)
      setDraft('')

      try {
        await onSaveProgressBeforeChat()
        if (!mountedRef.current || controller.signal.aborted) {
          if (timedOut && mountedRef.current) {
            setSendError({
              message:
                'Timed out while confirming your reading position. Please retry.',
              question,
            })
          }
          return
        }

        const response = await sendChatMessage(bookId, question, controller.signal, {
          languageCode: responseLanguage,
          passage: activePassage ?? null,
        })
        if (!mountedRef.current || controller.signal.aborted) {
          return
        }
        setBackendCompleted(response.is_completed)
        setMessages((prev) => [
          ...prev,
          response.user_message,
          response.assistant_message,
        ])
        if (activePassage) {
          onClearPendingPassage?.()
        }
      } catch (error: unknown) {
        if (!mountedRef.current) {
          return
        }
        if (timedOut) {
          setSendError({
            message: 'The response took too long and timed out. Please retry.',
            question,
          })
          return
        }
        if (
          controller.signal.aborted ||
          (error instanceof DOMException && error.name === 'AbortError')
        ) {
          return
        }
        setSendError({
          message:
            error instanceof Error
              ? error.message
              : 'Failed to get a reply. Please try again.',
          question,
        })
      } finally {
        window.clearTimeout(timeoutId)
        sendingRef.current = false
        if (sendAbortRef.current === controller) {
          sendAbortRef.current = null
        }
        if (mountedRef.current) {
          setSending(false)
          textareaRef.current?.focus()
        }
      }
    },
    [
      bookId,
      generatingRecap,
      isReadyToRead,
      onClearPendingPassage,
      onSaveProgressBeforeChat,
      pendingPassage,
      responseLanguage,
    ],
  )

  const handleGenerateRecapCard = async (mode: 'partial' | 'full') => {
    if (sendingRef.current || generatingRecap || !isReadyToRead) {
      return
    }
    if (mode === 'full' && !(backendCompleted || isCompleted)) {
      return
    }

    recapAbortRef.current?.abort()
    const controller = new AbortController()
    recapAbortRef.current = controller
    let timedOut = false
    const timeoutId = window.setTimeout(() => {
      timedOut = true
      controller.abort()
    }, RECAP_REQUEST_TIMEOUT_MS)

    setSendError(null)
    setConfirmClear(false)
    setElapsedSec(0)
    setGeneratingRecap(mode)

    try {
      await onSaveProgressBeforeChat()
      if (!mountedRef.current || controller.signal.aborted) {
        return
      }

      if (mode === 'full') {
        await generateFullBookRecap(bookId, controller.signal, responseLanguage)
      } else {
        await generateRecap(bookId, controller.signal, responseLanguage)
      }

      if (!mountedRef.current || controller.signal.aborted) {
        return
      }
      await reloadHistoryQuietly()
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return
      }
      if (timedOut) {
        setSendError({
          message: 'Recap generation timed out. Please retry.',
          question: '',
        })
        return
      }
      if (
        controller.signal.aborted ||
        (error instanceof DOMException && error.name === 'AbortError')
      ) {
        return
      }
      setSendError({
        message:
          error instanceof Error
            ? error.message
            : 'Could not generate recap.',
        question: '',
      })
    } finally {
      window.clearTimeout(timeoutId)
      if (recapAbortRef.current === controller) {
        recapAbortRef.current = null
      }
      if (mountedRef.current) {
        setGeneratingRecap(null)
      }
    }
  }

  const handleGenerateCardAudio = async (msg: ChatMessage) => {
    if (audioInFlightRef.current.has(msg.id)) {
      return
    }
    const existingState = cardAudio[msg.id]
    if (existingState?.status === 'loading') {
      return
    }

    audioInFlightRef.current.add(msg.id)
    revokeCardObjectUrl(msg.id)

    const msgType = msg.message_type ?? 'chat'
    const meta = msg.metadata ?? {}
    const audioLang =
      msg.language_code || responseLanguage

    setCardAudio((prev) => ({
      ...prev,
      [msg.id]: {
        status: 'loading',
        audioUrl: null,
        isObjectUrl: false,
        autoPlay: false,
        error: null,
        elapsedSec: 0,
      },
    }))

    try {
      if (msgType === 'recap_full') {
        const narrationText =
          typeof meta.narration_text === 'string' && meta.narration_text.trim()
            ? meta.narration_text
            : msg.content
        const result = await generateFullBookRecapAudio(bookId, {
          text: narrationText,
          cfi: currentCfi,
          language_code: audioLang,
          message_id: msg.id,
        })
        if (!mountedRef.current) {
          return
        }
        // Backend-local stream paths need an Authorization header (<audio> cannot send Bearer tokens),
        // so fetch them into a revocable Blob URL. External signed URLs (Supabase) play directly.
        const isBackendStreamUrl = result.audio_url.includes('/recap/full/audio/')
        let playableUrl = result.audio_url
        let isObjectUrl = false
        if (isBackendStreamUrl) {
          const audioResp = await authenticatedFetch(result.audio_url)
          if (!audioResp.ok) {
            throw new Error(`Could not load cached voice recap audio (status ${audioResp.status}).`)
          }
          const blob = await audioResp.blob()
          if (blob.size === 0) {
            throw new Error('Received empty audio data for this recap.')
          }
          if (!mountedRef.current) {
            return
          }
          playableUrl = URL.createObjectURL(blob)
          audioObjectUrlsRef.current.set(msg.id, playableUrl)
          isObjectUrl = true
        }
        setCardAudio((prev) => ({
          ...prev,
          [msg.id]: {
            status: 'ready',
            audioUrl: playableUrl,
            isObjectUrl,
            autoPlay: true,
            error: null,
            elapsedSec: 0,
          },
        }))
      } else {
        const recapCfi =
          typeof meta.cfi === 'string' ? meta.cfi : currentCfi
        const blob = await generateRecapAudio(bookId, {
          text: msg.content,
          cfi: recapCfi,
          language_code: audioLang,
          message_id: msg.id,
        })
        if (!mountedRef.current) {
          return
        }
        const objectUrl = URL.createObjectURL(blob)
        audioObjectUrlsRef.current.set(msg.id, objectUrl)
        setCardAudio((prev) => ({
          ...prev,
          [msg.id]: {
            status: 'ready',
            audioUrl: objectUrl,
            isObjectUrl: true,
            autoPlay: true,
            error: null,
            elapsedSec: 0,
          },
        }))
      }
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return
      }
      setCardAudio((prev) => ({
        ...prev,
        [msg.id]: {
          status: 'error',
          audioUrl: null,
          isObjectUrl: false,
          autoPlay: false,
          error:
            error instanceof Error
              ? error.message
              : 'Could not generate voice recap audio.',
          elapsedSec: 0,
        },
      }))
    } finally {
      audioInFlightRef.current.delete(msg.id)
    }
  }

  const handleCardAudioPlaybackError = useCallback(
    (messageId: string) => {
      revokeCardObjectUrl(messageId)
      if (!mountedRef.current) {
        return
      }
      setCardAudio((prev) => ({
        ...prev,
        [messageId]: {
          status: 'error',
          audioUrl: null,
          isObjectUrl: false,
          autoPlay: false,
          error: 'Audio could not be played. Click Retry audio to load it again.',
          elapsedSec: 0,
        },
      }))
    },
    [revokeCardObjectUrl],
  )

  const handleClearConfirmed = async () => {
    if (clearing || sendingRef.current || generatingRecap) {
      return
    }
    setClearing(true)
    setSendError(null)
    try {
      await clearChatHistory(bookId)
      if (!mountedRef.current) {
        return
      }
      setMessages([])
      setCardAudio({})
      setConfirmClear(false)
    } catch (error: unknown) {
      if (!mountedRef.current) {
        return
      }
      setSendError({
        message:
          error instanceof Error
            ? error.message
            : 'Could not clear conversation history.',
        question: '',
      })
    } finally {
      if (mountedRef.current) {
        setClearing(false)
      }
    }
  }

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void submitQuestion(draft)
    }
  }

  const handlePassageAction = (action: Exclude<PassageAction, 'custom'>) => {
    if (!pendingPassage) {
      return
    }
    void submitQuestion(PASSAGE_ACTION_PROMPTS[action], {
      ...pendingPassage,
      action,
    })
  }

  const effectiveCompleted = backendCompleted || isCompleted

  const renderMessage = (msg: ChatMessage) => {
    const msgType = msg.message_type ?? 'chat'
    const langBadge = getLanguageBadge(msg.language_code, languages)

    // Structured Reading Recap card (partial or full-book)
    if (msgType === 'recap_partial' || msgType === 'recap_full') {
      const isFull = msgType === 'recap_full'
      const meta = msg.metadata ?? {}
      const localAudio = cardAudio[msg.id]
      // Always resolve audio on demand via authenticated POST endpoints rather than
      // mounting unauthenticated cached stream URLs directly in <audio src>.
      const activeAudioUrl =
        localAudio?.status === 'ready' ? localAudio.audioUrl : null
      const audioLoading = localAudio?.status === 'loading'
      const audioError = localAudio?.status === 'error' ? localAudio.error : null
      const shouldAutoPlay = Boolean(localAudio?.autoPlay)
      const recapCfi = typeof meta.cfi === 'string' ? meta.cfi : null
      const positionChanged =
        !isFull && !activeAudioUrl && currentCfi !== null && recapCfi !== null && currentCfi !== recapCfi

      const metaSummary = isFull
        ? `Complete book${typeof meta.chapters_included === 'number' ? ` · ${meta.chapters_included} ch.` : ''}`
        : `Through ${Math.round(
            typeof meta.progress_percent === 'number'
              ? meta.progress_percent
              : msg.boundary_progress_percent ?? 0,
          )}%`

      return (
        <article
          key={msg.id}
          className={`recap-card ${isFull ? 'recap-card--full' : ''}`}
          aria-label={isFull ? 'Full-book recap card' : 'Reading recap card'}
        >
          <div className="recap-card-head">
            <div className="recap-card-title-group">
              <span className="recap-card-kind">
                {isFull ? 'Full-book recap' : 'Reading recap'}
              </span>
              <span className="recap-card-meta">{metaSummary}</span>
            </div>
            {langBadge && <span className="recap-card-lang">{langBadge}</span>}
          </div>

          {isFull ? (
            <div className="recap-card-sections">
              {typeof meta.overall_story === 'string' && meta.overall_story.trim() ? (
                <section className="recap-card-section">
                  <h4>Overview</h4>
                  <p>{meta.overall_story}</p>
                </section>
              ) : (
                <div className="recap-card-prose">
                  <p>{msg.content}</p>
                </div>
              )}
              {asStringArray(meta.major_events).length > 0 && (
                <section className="recap-card-section">
                  <h4>Major events</h4>
                  <ul>
                    {asStringArray(meta.major_events).map((ev, i) => (
                      <li key={i}>{ev}</li>
                    ))}
                  </ul>
                </section>
              )}
              {typeof meta.character_development === 'string' &&
                meta.character_development.trim() && (
                  <section className="recap-card-section">
                    <h4>Characters</h4>
                    <p>{meta.character_development}</p>
                  </section>
                )}
              {asStringArray(meta.themes).length > 0 && (
                <section className="recap-card-section">
                  <h4>Themes</h4>
                  <ul className="recap-card-themes">
                    {asStringArray(meta.themes).map((t, i) => (
                      <li key={i}>{t}</li>
                    ))}
                  </ul>
                </section>
              )}
              {typeof meta.ending === 'string' && meta.ending.trim() && (
                <section className="recap-card-section">
                  <h4>Ending</h4>
                  <p>{meta.ending}</p>
                </section>
              )}
            </div>
          ) : (
            <div className="recap-card-prose">
              {msg.content
                .split(/\n{2,}/)
                .map((part) => part.trim())
                .filter(Boolean)
                .map((paragraph, idx) => (
                  <p key={idx}>{paragraph}</p>
                ))}
            </div>
          )}

          <RecapAudioPlayer
            label={langBadge ? `Voice recap · ${langBadge}` : 'Voice recap'}
            audioUrl={activeAudioUrl}
            autoPlayOnLoad={shouldAutoPlay}
            isGenerating={audioLoading}
            generatingText="Preparing…"
            errorMessage={audioError}
            staleNotice={
              positionChanged
                ? 'Reading position changed. Generate a new recap for updated audio.'
                : null
            }
            ariaLabel={isFull ? 'Full-book voice recap player' : 'Voice recap player'}
            onRequestGenerate={() => void handleGenerateCardAudio(msg)}
            onError={() => handleCardAudioPlaybackError(msg.id)}
          />
        </article>
      )
    }

    // Regular chat or passage question turn
    const passageMeta = msg.role === 'user' ? asPassageMeta(msg.metadata) : null

    return (
      <article
        key={msg.id}
        className={`chat-bubble chat-bubble-${msg.role}`}
      >
        {msg.role === 'assistant' && langBadge && msg.language_code && msg.language_code !== 'en-IN' && (
          <span className="chat-msg-lang-tag">{langBadge}</span>
        )}
        {passageMeta && (
          <blockquote className="chat-passage-quote">
            <span className="chat-passage-action-label">
              {passageMeta.action === 'explain' && 'Explain passage'}
              {passageMeta.action === 'translate' && 'Translate passage'}
              {passageMeta.action === 'clarify' && 'Clarify passage'}
              {(!passageMeta.action || passageMeta.action === 'custom') && 'Selected passage'}
            </span>
            {passageMeta.text.length > 240
              ? `${passageMeta.text.slice(0, 240).trim()}…`
              : passageMeta.text}
          </blockquote>
        )}
        <div className="chat-bubble-content">
          {msg.content
            .split(/\n{2,}/)
            .map((part) => part.trim())
            .filter(Boolean)
            .map((paragraph, idx) => (
              <p key={idx}>{paragraph}</p>
            ))}
        </div>
        {msg.role === 'assistant' && <SourceList sources={msg.sources} />}
      </article>
    )
  }

  return (
    <aside className="chat-drawer" aria-label="Book Companion">
      <div className="chat-header">
        <div className="chat-header-title">
          <h2>Book Companion</h2>
          <span className="chat-header-book" title={bookTitle}>
            {bookTitle}
          </span>
          <div className="chat-header-subrow">
            <span
              className={`chat-boundary-note ${effectiveCompleted ? 'chat-boundary-complete' : ''}`}
            >
              {effectiveCompleted ? 'Full book unlocked' : 'Spoiler-safe'}
            </span>
            <button
              type="button"
              className="chat-book-lang-btn"
              onClick={() => setEditingBookLang((prev) => !prev)}
              aria-expanded={editingBookLang}
              title="Edit detected book language"
            >
              Book: {getLanguageBadge(bookLanguage, languages)}
            </button>
          </div>
        </div>

        <div className="chat-header-actions">
          {messages.length > 0 && !confirmClear && (
            <button
              type="button"
              className="chat-clear-btn"
              onClick={() => setConfirmClear(true)}
              disabled={isBusy || clearing}
            >
              Clear
            </button>
          )}
          <button
            type="button"
            className="toc-close"
            onClick={onClose}
            aria-label="Close Book Companion"
          >
            <IconX size={17} />
          </button>
        </div>
      </div>

      {editingBookLang && (
        <div className="chat-book-lang-bar">
          <span>Original language</span>
          <LanguageSelector
            value={bookLanguage}
            languages={languages}
            onChange={(code) => void handleChangeBookLanguage(code)}
            disabled={savingLang}
            ariaLabel="Original book language"
          />
        </div>
      )}

      {/* Unified Recap Controls */}
      <div className="companion-tools" role="region" aria-label="Recap actions">
        <div className="companion-tools-row">
          <button
            type="button"
            className="reader-btn companion-tool-btn"
            onClick={() => void handleGenerateRecapCard('partial')}
            disabled={!isReadyToRead || isBusy}
          >
            {generatingRecap === 'partial' ? (
              <span className="spinner" aria-hidden="true" />
            ) : (
              <IconBookmark size={14} />
            )}
            <span>
              {generatingRecap === 'partial' ? 'Recapping…' : 'Recap so far'}
            </span>
          </button>

          <button
            type="button"
            className={`reader-btn companion-tool-btn ${effectiveCompleted ? 'reader-btn-complete' : ''}`}
            onClick={() => void handleGenerateRecapCard('full')}
            disabled={!isReadyToRead || !effectiveCompleted || isBusy}
            title={
              effectiveCompleted
                ? 'Generate a full-book recap'
                : 'Finish the book (98%+) to unlock full-book recap'
            }
          >
            {generatingRecap === 'full' ? (
              <span className="spinner" aria-hidden="true" />
            ) : (
              <IconBookOpen size={14} />
            )}
            <span>
              {generatingRecap === 'full' ? 'Generating…' : 'Full-book recap'}
            </span>
          </button>
        </div>
        <button
          type="button"
          className={`reader-btn companion-tool-btn companion-voice-btn ${voiceOpen ? 'is-active' : ''}`}
          onClick={() => setVoiceOpen((prev) => !prev)}
          disabled={!isReadyToRead}
          aria-pressed={voiceOpen}
          title="Start hands-free voice conversation with Book Companion"
        >
          <IconMic size={14} />
          <span>{voiceOpen ? 'Hide Live Voice' : 'Live Voice'}</span>
        </button>
        {!effectiveCompleted && (
          <p className="companion-lock-note">
            Full-book recap unlocks after you finish this book.
          </p>
        )}
        {progressPercent >= 100 && (
          <Link to={`/podcast/${bookId}`} className="companion-podcast-link">
            <IconHeadphones size={14} />
            <span>Open Podcast Studio</span>
          </Link>
        )}
      </div>

      {voiceOpen && (
        <VoiceModePanel
          bookId={bookId}
          isReadyToRead={isReadyToRead}
          responseLanguageLabel={getLanguageBadge(responseLanguage, languages)}
          onSaveProgressBeforeVoice={onSaveProgressBeforeChat}
          onTurnCompleted={() => {
            void reloadHistoryQuietly()
          }}
          onClose={() => {
            setVoiceOpen(false)
            void reloadHistoryQuietly()
          }}
        />
      )}

      {confirmClear && (
        <div
          className="chat-confirm-bar"
          role="region"
          aria-label="Confirm clear conversation"
        >
          <span>Clear all messages and recap cards?</span>
          <div className="chat-confirm-actions">
            <button
              type="button"
              className="reader-btn reader-btn-compact"
              onClick={() => setConfirmClear(false)}
              disabled={clearing}
            >
              Cancel
            </button>
            <button
              type="button"
              className="reader-btn reader-btn-compact chat-confirm-danger"
              onClick={() => void handleClearConfirmed()}
              disabled={clearing}
            >
              {clearing ? 'Clearing…' : 'Clear'}
            </button>
          </div>
        </div>
      )}

      <div className="chat-messages" aria-live="polite">
        {historyLoading && (
          <p className="chat-empty-note">Loading companion…</p>
        )}

        {!historyLoading && historyError && (
          <div className="chat-error-box" role="alert">
            <p>{historyError}</p>
            <button
              type="button"
              className="reader-btn reader-btn-compact"
              onClick={() => {
                setHistoryLoading(true)
                setHistoryError(null)
                setLoadAttempt((prev) => prev + 1)
              }}
            >
              Retry
            </button>
          </div>
        )}

        {!historyLoading &&
          !historyError &&
          messages.length === 0 &&
          !isBusy && (
            <div className="chat-empty-state">
              <p className="chat-empty-heading">
                {effectiveCompleted
                  ? 'Ask about the full story, generate a recap, or discuss any passage.'
                  : 'Ask about characters or ideas up to your current page — or generate a spoiler-free recap above.'}
              </p>
              <div className="chat-starters">
                {STARTER_QUESTIONS.map((q) => (
                  <button
                    key={q}
                    type="button"
                    className="chat-starter-chip"
                    onClick={() => void submitQuestion(q)}
                    disabled={!isReadyToRead || isBusy}
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          )}

        {messages.map(renderMessage)}

        {isBusy && (
          <article className="chat-bubble chat-bubble-assistant chat-bubble-pending">
            <p className="chat-thinking">
              <span className="spinner" aria-hidden="true" />
              <span>
                {generatingRecap === 'full'
                  ? 'Writing full-book recap'
                  : generatingRecap === 'partial'
                    ? 'Writing spoiler-free recap'
                    : 'Thinking'}
                {elapsedSec > 0 ? `… (${elapsedSec}s)` : '…'}
              </span>
            </p>
          </article>
        )}

        {sendError && (
          <div className="chat-error-box" role="alert">
            <p>{sendError.message}</p>
            {sendError.question && (
              <button
                type="button"
                className="reader-btn reader-btn-compact reader-btn-primary"
                onClick={() => void submitQuestion(sendError.question)}
                disabled={isBusy || !isReadyToRead}
              >
                Retry
              </button>
            )}
          </div>
        )}

        <div ref={scrollEndRef} />
      </div>

      {/* Selected Passage Context */}
      {pendingPassage && (
        <div
          className="passage-attach"
          role="region"
          aria-label="Selected passage"
        >
          <div className="passage-attach-head">
            <span className="passage-attach-label">Selected passage</span>
            <button
              type="button"
              className="toc-close"
              onClick={() => onClearPendingPassage?.()}
              aria-label="Remove selected passage"
            >
              <IconX size={14} />
            </button>
          </div>
          <p className="passage-attach-text">{pendingPassage.text}</p>
          <div className="passage-actions-row">
            <button
              type="button"
              className="passage-action-btn"
              onClick={() => handlePassageAction('explain')}
              disabled={isBusy || !isReadyToRead}
            >
              Explain
            </button>
            <button
              type="button"
              className="passage-action-btn"
              onClick={() => handlePassageAction('translate')}
              disabled={isBusy || !isReadyToRead}
            >
              Translate
            </button>
            <button
              type="button"
              className="passage-action-btn"
              onClick={() => handlePassageAction('clarify')}
              disabled={isBusy || !isReadyToRead}
            >
              Clarify
            </button>
          </div>
        </div>
      )}

      <form
        className="chat-composer"
        onSubmit={(event) => {
          event.preventDefault()
          void submitQuestion(draft)
        }}
      >
        <textarea
          ref={textareaRef}
          className="chat-input"
          rows={2}
          value={draft}
          maxLength={MAX_QUESTION_LENGTH}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={
            pendingPassage
              ? 'Ask a custom question about this passage…'
              : isReadyToRead
                ? 'Ask about what you have read…'
                : 'Preparing your book…'
          }
          disabled={!isReadyToRead || isBusy}
          aria-label="Ask a question in Book Companion"
        />
        <div className="chat-composer-footer">
          <LanguageSelector
            value={responseLanguage}
            languages={languages}
            onChange={(code) => void handleChangeResponseLanguage(code)}
            disabled={savingLang}
            ariaLabel="Companion response language"
          />
          <button
            type="submit"
            className="reader-btn reader-btn-primary chat-send-btn"
            disabled={!isReadyToRead || isBusy || !draft.trim()}
          >
            {sending ? 'Sending…' : 'Send'}
          </button>
        </div>
      </form>
    </aside>
  )
}
