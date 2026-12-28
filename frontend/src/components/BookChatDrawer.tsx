import { useCallback, useEffect, useRef, useState } from 'react'
import {
  clearChatHistory,
  fetchChatHistory,
  sendChatMessage,
  type ChatMessage,
  type ChatSourceReference,
} from '../services/books'
import { IconX } from './Icons'
import './BookChatDrawer.css'

const STARTER_QUESTIONS = [
  "Summarize what I've read so far.",
  'Explain the main characters.',
  'What is happening in the current chapter?',
  'Explain the recent events.',
]

const CHAT_REQUEST_TIMEOUT_MS = 90_000
const MAX_QUESTION_LENGTH = 2000

interface BookChatDrawerProps {
  bookId: string
  isCompleted: boolean
  isReadyToRead: boolean
  onSaveProgressBeforeChat: () => Promise<void>
  onClose: () => void
}

function SourceList({ sources }: { sources: ChatSourceReference[] }) {
  const [expanded, setExpanded] = useState(false)
  if (sources.length === 0) {
    return null
  }

  // Deduplicate chapter labels for a compact summary row.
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
            <li key={`${src.spine_index}-${src.chunk_index}`} className="chat-source-item">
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

export function BookChatDrawer({
  bookId,
  isCompleted,
  isReadyToRead,
  onSaveProgressBeforeChat,
  onClose,
}: BookChatDrawerProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [historyLoading, setHistoryLoading] = useState(true)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [backendCompleted, setBackendCompleted] = useState(isCompleted)
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [elapsedSec, setElapsedSec] = useState(0)
  const [sendError, setSendError] = useState<{
    message: string
    question: string
  } | null>(null)
  const [confirmClear, setConfirmClear] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [loadAttempt, setLoadAttempt] = useState(0)

  const sendingRef = useRef(false)
  const sendAbortRef = useRef<AbortController | null>(null)
  const scrollEndRef = useRef<HTMLDivElement | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)
  const mountedRef = useRef(true)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      sendAbortRef.current?.abort()
    }
  }, [])

  // Load persisted conversation history whenever the drawer opens for a book.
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
            : 'Could not load conversation history.',
        )
        setHistoryLoading(false)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [bookId, loadAttempt])

  // Track elapsed seconds while waiting for a reply.
  useEffect(() => {
    if (!sending) {
      return
    }
    const timer = window.setInterval(() => {
      setElapsedSec((prev) => prev + 1)
    }, 1000)
    return () => {
      window.clearInterval(timer)
      setElapsedSec(0)
    }
  }, [sending])

  // Auto-scroll to newest message as conversation grows or while generating.
  useEffect(() => {
    scrollEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages.length, sending, historyLoading])

  const submitQuestion = useCallback(
    async (rawQuestion: string) => {
      const question = rawQuestion.trim()
      if (!question || sendingRef.current || !isReadyToRead) {
        return
      }
      if (question.length > MAX_QUESTION_LENGTH) {
        setSendError({
          message: `Please keep your question under ${MAX_QUESTION_LENGTH} characters.`,
          question,
        })
        return
      }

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
              message: 'Timed out while confirming your reading position. Please retry.',
              question,
            })
          }
          return
        }

        const response = await sendChatMessage(bookId, question, controller.signal)
        if (!mountedRef.current || controller.signal.aborted) {
          return
        }
        setBackendCompleted(response.is_completed)
        setMessages((prev) => [
          ...prev,
          response.user_message,
          response.assistant_message,
        ])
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
    [bookId, isReadyToRead, onSaveProgressBeforeChat],
  )

  const handleClearConfirmed = async () => {
    if (clearing || sendingRef.current) {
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

  const effectiveCompleted = backendCompleted || isCompleted

  return (
    <aside
      className="chat-drawer"
      aria-label="Ask about this book"
    >
      <div className="chat-header">
        <div className="chat-header-title">
          <h2>Book Chat</h2>
          <span
            className={`chat-boundary-note ${effectiveCompleted ? 'chat-boundary-complete' : ''}`}
          >
            {effectiveCompleted
              ? 'Full-book discussion active'
              : 'Spoiler protection active'}
          </span>
        </div>

        <div className="chat-header-actions">
          {messages.length > 0 && !confirmClear && (
            <button
              type="button"
              className="chat-clear-btn"
              onClick={() => setConfirmClear(true)}
              disabled={sending || clearing}
            >
              Clear
            </button>
          )}
          <button
            type="button"
            className="toc-close"
            onClick={onClose}
            aria-label="Close book chat"
          >
            <IconX size={17} />
          </button>
        </div>
      </div>

      {confirmClear && (
        <div className="chat-confirm-bar" role="region" aria-label="Confirm clear chat">
          <span>Clear all messages for this book?</span>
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
          <p className="chat-empty-note">Loading conversation…</p>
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

        {!historyLoading && !historyError && messages.length === 0 && !sending && (
          <div className="chat-empty-state">
            <p className="chat-empty-heading">
              {effectiveCompleted
                ? 'Discuss the full story, characters, or ending.'
                : 'Ask about characters, scenes, or ideas up to your current page.'}
            </p>
            <div className="chat-starters">
              {STARTER_QUESTIONS.map((q) => (
                <button
                  key={q}
                  type="button"
                  className="chat-starter-chip"
                  onClick={() => void submitQuestion(q)}
                  disabled={!isReadyToRead || sending}
                >
                  {q}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((msg) => (
          <article
            key={msg.id}
            className={`chat-bubble chat-bubble-${msg.role}`}
          >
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
        ))}

        {sending && (
          <article className="chat-bubble chat-bubble-assistant chat-bubble-pending">
            <p className="chat-thinking">
              Thinking{elapsedSec > 0 ? `… (${elapsedSec}s)` : '…'}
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
                disabled={sending || !isReadyToRead}
              >
                Retry
              </button>
            )}
          </div>
        )}

        <div ref={scrollEndRef} />
      </div>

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
            isReadyToRead
              ? 'Ask about what you have read…'
              : 'Preparing your book…'
          }
          disabled={!isReadyToRead || sending}
          aria-label="Ask a question about this book"
        />
        <div className="chat-composer-footer">
          <span className="chat-hint">Enter to send · Shift+Enter for newline</span>
          <button
            type="submit"
            className="reader-btn reader-btn-primary chat-send-btn"
            disabled={!isReadyToRead || sending || !draft.trim()}
          >
            {sending ? 'Sending…' : 'Send'}
          </button>
        </div>
      </form>
    </aside>
  )
}
