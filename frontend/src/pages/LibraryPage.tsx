import { type ChangeEvent, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  fetchBooks,
  getBookCoverUrl,
  uploadBook,
  type Book,
} from '../services/books'
import { fetchHealth, type HealthResponse } from '../services/health'
import '../App.css'

type ConnectionState =
  | { status: 'loading' }
  | { status: 'connected'; data: HealthResponse }
  | { status: 'error'; message: string }

type LibraryState =
  | { status: 'loading' }
  | { status: 'ready'; books: Book[] }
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
        </div>
      </article>
    </Link>
  )
}

export function LibraryPage() {
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const [healthAttempt, setHealthAttempt] = useState(0)
  const [connection, setConnection] = useState<ConnectionState>({
    status: 'loading',
  })

  const [libraryAttempt, setLibraryAttempt] = useState(0)
  const [library, setLibrary] = useState<LibraryState>({ status: 'loading' })

  const [isUploading, setIsUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)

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
        const message =
          error instanceof Error
            ? error.message
            : 'Unable to load your library.'
        setLibrary({ status: 'error', message })
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [libraryAttempt])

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
    fileInputRef.current?.click()
  }

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''

    if (!file) {
      return
    }

    setIsUploading(true)
    setUploadError(null)

    try {
      await uploadBook(file)
      setLibrary({ status: 'loading' })
      setLibraryAttempt((previous) => previous + 1)
    } catch (error: unknown) {
      const message =
        error instanceof Error ? error.message : 'Failed to upload EPUB.'
      setUploadError(message)
    } finally {
      setIsUploading(false)
    }
  }

  const isEmpty = library.status === 'ready' && library.books.length === 0

  return (
    <div className="page">
      <header className="top-bar">
        <div className="brand">
          <h1>InkWhisper</h1>
          <p className="subtitle">Your EPUB library</p>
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

        {library.status === 'loading' && (
          <section className="state-panel" aria-live="polite">
            <p className="state-title">Loading your library…</p>
            <p className="state-detail">Fetching books from the backend.</p>
          </section>
        )}

        {library.status === 'error' && (
          <section className="state-panel state-error" role="alert">
            <p className="state-title">Could not load your library</p>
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

        {isEmpty && (
          <section className="state-panel">
            <p className="state-title">No books yet</p>
            <p className="state-detail">
              Upload an EPUB file to start building your InkWhisper library.
            </p>
            <button
              type="button"
              className="primary-button"
              onClick={handleOpenUpload}
              disabled={isUploading}
            >
              {isUploading ? 'Uploading…' : 'Upload EPUB'}
            </button>
          </section>
        )}

        {library.status === 'ready' && library.books.length > 0 && (
          <section aria-label="Uploaded books">
            <div className="library-meta">
              <span>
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
