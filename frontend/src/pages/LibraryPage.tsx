import { type ChangeEvent, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../hooks/useAuth'
import {
  ApiError,
  fetchBooks,
  getBookCoverUrl,
  uploadBook,
  type Book,
} from '../services/books'
import { fetchHealth, type HealthResponse } from '../services/health'
import '../App.css'
import './AuthPages.css'

type ConnectionState =
  | { status: 'loading' }
  | { status: 'connected'; data: HealthResponse }
  | { status: 'error'; message: string }

type LibraryState =
  | { status: 'loading' }
  | { status: 'ready'; books: Book[] }
  | { status: 'unauthorized'; message: string }
  | { status: 'error'; message: string }

interface BookCardProps {
  book: Book
}

function BookCard({ book }: BookCardProps) {
  const [failedCoverUrl, setFailedCoverUrl] = useState<string | null>(null)
  const coverUrl = getBookCoverUrl(book)
  const showImage = Boolean(coverUrl) && failedCoverUrl !== coverUrl

  return (
    <Link to={`/reader/${book.id}`} className="book-card-link">
      <article className="book-card">
        <div className="book-cover">
          {showImage ? (
            <img
              src={coverUrl!}
              alt={`Cover of ${book.title}`}
              loading="lazy"
              onError={() => setFailedCoverUrl(coverUrl)}
            />
          ) : (
            <div className="book-cover-placeholder" aria-hidden="true">
              <span className="placeholder-title">{book.title}</span>
            </div>
          )}
        </div>
        <div className="book-info">
          <h2 className="book-title" title={book.title}>
            {book.title}
          </h2>
          <p className="book-author" title={book.author ?? 'Unknown author'}>
            {book.author ?? 'Unknown author'}
          </p>
          <span className="book-card-action">Continue reading →</span>
        </div>
      </article>
    </Link>
  )
}

export function LibraryPage() {
  const { user, loading: authLoading, signOut } = useAuth()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [signingOut, setSigningOut] = useState(false)

  const [healthAttempt, setHealthAttempt] = useState(0)
  const [connection, setConnection] = useState<ConnectionState>({
    status: 'loading',
  })

  const [libraryAttempt, setLibraryAttempt] = useState(0)
  const [library, setLibrary] = useState<LibraryState>({ status: 'loading' })

  const [isUploading, setIsUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [uploadSuccess, setUploadSuccess] = useState<Book | null>(null)
  const activeUserId = user?.id ?? null

  useEffect(() => {
    const controller = new AbortController()
    let active = true

    fetchHealth(controller.signal)
      .then((data) => {
        if (active) {
          setConnection({ status: 'connected', data })
        }
      })
      .catch((error: unknown) => {
        if (
          !active ||
          (error instanceof DOMException && error.name === 'AbortError')
        ) {
          return
        }
        const message =
          error instanceof Error
            ? error.message
            : 'Unable to reach the backend service.'
        setConnection({ status: 'error', message })
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [healthAttempt])

  useEffect(() => {
    // Wait until auth session restoration settles so the request carries any active Bearer token.
    if (authLoading) {
      return
    }
    const controller = new AbortController()
    let active = true

    fetchBooks(controller.signal)
      .then((books) => {
        if (active) {
          setLibrary({ status: 'ready', books })
        }
      })
      .catch((error: unknown) => {
        if (
          !active ||
          (error instanceof DOMException && error.name === 'AbortError')
        ) {
          return
        }
        if (error instanceof ApiError && error.status === 401) {
          setLibrary({
            status: 'unauthorized',
            message:
              'Your session is missing or has expired. Please log in to load your library.',
          })
          return
        }
        const message =
          error instanceof Error
            ? error.message
            : 'Library data is temporarily unavailable. Please try again.'
        setLibrary({ status: 'error', message })
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [libraryAttempt, authLoading, activeUserId])

  const handleRetryHealth = () => {
    setConnection({ status: 'loading' })
    setHealthAttempt((previous) => previous + 1)
  }

  const handleRetryLibrary = () => {
    setLibrary({ status: 'loading' })
    setLibraryAttempt((previous) => previous + 1)
  }

  const handleOpenUpload = () => {
    setUploadError(null)
    setUploadSuccess(null)
    fileInputRef.current?.click()
  }

  const handleSignOut = async () => {
    if (signingOut) {
      return
    }
    setSigningOut(true)
    setUploadSuccess(null)
    const { error } = await signOut()
    setSigningOut(false)
    if (error) {
      setUploadError(error)
    } else {
      setLibrary({ status: 'loading' })
      setLibraryAttempt((previous) => previous + 1)
    }
  }

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''

    if (!file) {
      return
    }

    setIsUploading(true)
    setUploadError(null)
    setUploadSuccess(null)

    try {
      const created = await uploadBook(file)
      setUploadSuccess(created)
      setLibrary({ status: 'loading' })
      setLibraryAttempt((previous) => previous + 1)
    } catch (error: unknown) {
      if (error instanceof ApiError && error.status === 401) {
        setUploadError('Please log in before uploading a book.')
      } else {
        const message =
          error instanceof Error ? error.message : 'Failed to upload EPUB.'
        setUploadError(message)
      }
    } finally {
      setIsUploading(false)
    }
  }

  const isEmpty = library.status === 'ready' && library.books.length === 0
  const displayName = user?.email ? user.email.split('@')[0] : null

  return (
    <div className="page">
      <header className="top-bar">
        <div className="brand">
          <h1>InkWhisper</h1>
          <p className="subtitle">
            {displayName ? `${displayName}'s reading shelf` : 'Your EPUB library'}
          </p>
        </div>

        <div className="header-actions">
          <div
            className={`connection-pill connection-${connection.status}`}
            role="status"
            aria-live="polite"
            title={
              connection.status === 'connected'
                ? `${connection.data.service}: ${connection.data.status}`
                : connection.status === 'error'
                  ? connection.message
                  : 'Checking backend connection'
            }
          >
            <span className="status-dot" aria-hidden="true" />
            <span>
              {connection.status === 'loading' && 'Connecting…'}
              {connection.status === 'connected' && 'API Connected'}
              {connection.status === 'error' && 'API Offline'}
            </span>
            {connection.status === 'error' && (
              <button
                type="button"
                className="pill-retry"
                onClick={handleRetryHealth}
              >
                Retry
              </button>
            )}
          </div>

          <input
            ref={fileInputRef}
            type="file"
            accept=".epub,application/epub+zip"
            className="visually-hidden"
            onChange={handleFileChange}
            disabled={isUploading}
          />
          <button
            type="button"
            className="primary-button"
            onClick={handleOpenUpload}
            disabled={isUploading}
          >
            {isUploading ? 'Uploading…' : 'Upload EPUB'}
          </button>

          {!authLoading && user && (
            <div className="account-controls">
              {user.email && (
                <span className="account-email" title={user.email}>
                  {user.email}
                </span>
              )}
              <button
                type="button"
                className="secondary-button"
                onClick={() => void handleSignOut()}
                disabled={signingOut}
              >
                {signingOut ? 'Logging out…' : 'Log out'}
              </button>
            </div>
          )}

          {!authLoading && !user && (
            <Link to="/login" className="secondary-button account-link-btn">
              Log in
            </Link>
          )}
        </div>
      </header>

      <main className="library-content">
        {uploadError && (
          <div className="alert alert-error" role="alert">
            <span>{uploadError}</span>
            <button
              type="button"
              className="alert-dismiss"
              onClick={() => setUploadError(null)}
              aria-label="Dismiss upload error"
            >
              ×
            </button>
          </div>
        )}

        {uploadSuccess && (
          <div className="alert alert-success" role="status">
            <span>
              Added <strong>{uploadSuccess.title}</strong> to your library.{' '}
              <Link
                to={`/reader/${uploadSuccess.id}`}
                className="alert-inline-link"
              >
                Open book
              </Link>
            </span>
            <button
              type="button"
              className="alert-dismiss"
              onClick={() => setUploadSuccess(null)}
              aria-label="Dismiss upload notice"
            >
              ×
            </button>
          </div>
        )}

        {(authLoading || library.status === 'loading') && (
          <section className="state-panel" aria-live="polite">
            <p className="state-title">Loading your library…</p>
            <p className="state-detail">
              Fetching your books and preparing your reading shelf.
            </p>
          </section>
        )}

        {!authLoading && library.status === 'unauthorized' && (
          <section className="state-panel" role="alert">
            <p className="state-title">Sign in required</p>
            <p className="state-detail">{library.message}</p>
            <div className="state-actions">
              <Link to="/login" className="primary-button account-link-btn">
                Log in
              </Link>
              <button
                type="button"
                className="secondary-button"
                onClick={handleRetryLibrary}
              >
                Retry
              </button>
            </div>
          </section>
        )}

        {!authLoading && library.status === 'error' && (
          <section className="state-panel state-error" role="alert">
            <p className="state-title">Library data is unavailable</p>
            <p className="state-detail">{library.message}</p>
            <button
              type="button"
              className="secondary-button"
              onClick={handleRetryLibrary}
            >
              Retry
            </button>
          </section>
        )}

        {!authLoading && isEmpty && (
          <section className="state-panel">
            <p className="state-title">Your library is empty</p>
            <p className="state-detail">
              Upload your first EPUB to start reading with saved progress,
              spoiler-aware recaps, voice summaries, and interactive book chat.
            </p>
            <button
              type="button"
              className="primary-button"
              onClick={handleOpenUpload}
              disabled={isUploading}
            >
              {isUploading ? 'Uploading…' : 'Upload your first EPUB'}
            </button>
          </section>
        )}

        {!authLoading && library.status === 'ready' && library.books.length > 0 && (
          <section aria-label="Uploaded books">
            <div className="library-heading-row">
              <h2 className="library-section-title">My Library</h2>
              <span className="library-count">
                {library.books.length}{' '}
                {library.books.length === 1 ? 'book' : 'books'}
              </span>
            </div>
            <div className="book-grid">
              {library.books.map((book) => (
                <BookCard key={book.id} book={book} />
              ))}
            </div>
          </section>
        )}
      </main>
    </div>
  )
}
