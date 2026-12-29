import {
  type ChangeEvent,
  type DragEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { Link } from 'react-router-dom'
import { BookCover } from '../components/BookCover'
import { BrandMark } from '../components/BrandMark'
import {
  IconAlert,
  IconArrowRight,
  IconBookOpen,
  IconBookshelf,
  IconCheck,
  IconHeadphones,
  IconLogOut,
  IconSearch,
  IconTrash,
  IconUpload,
  IconX,
} from '../components/Icons'
import { LandingPage } from '../components/LandingPage'
import { useAuth } from '../hooks/useAuth'
import {
  ApiError,
  deleteBook,
  fetchBooks,
  fetchReadingProgress,
  getBookCoverUrl,
  getBookReaderPath,
  uploadBook,
  type Book,
  type ReadingProgress,
} from '../services/books'
import '../App.css'
import './LibraryPage.css'

const COMPLETION_THRESHOLD_PERCENT = 98
const PODCAST_COMPLETION_THRESHOLD_PERCENT = 100

type LibraryState =
  | { status: 'loading' }
  | { status: 'ready'; books: Book[] }
  | { status: 'unauthorized'; message: string }
  | { status: 'error'; message: string }

function formatLastRead(isoDate: string | null): string | null {
  if (!isoDate) {
    return null
  }
  const timestamp = Date.parse(isoDate)
  if (!Number.isFinite(timestamp)) {
    return null
  }
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
  }).format(new Date(timestamp))
}

function getInitials(email: string | undefined): string {
  if (!email) {
    return 'IW'
  }
  const local = email.split('@')[0] ?? ''
  const parts = local.split(/[._-]+/).filter(Boolean)
  if (parts.length >= 2) {
    return `${parts[0][0]}${parts[1][0]}`.toUpperCase()
  }
  return local.slice(0, 2).toUpperCase() || 'IW'
}

interface BookCardProps {
  book: Book
  progress: ReadingProgress | undefined
  onDelete: (book: Book) => Promise<void>
}

function BookCard({ book, progress, onDelete }: BookCardProps) {
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const coverUrl = getBookCoverUrl(book)
  const hasProgress = Boolean(progress?.has_progress)
  const pct = hasProgress ? Math.round(progress!.progress_percent) : 0
  const isCompleted = hasProgress && progress!.progress_percent >= COMPLETION_THRESHOLD_PERCENT
  const isPodcastReady =
    hasProgress && progress!.progress_percent >= PODCAST_COMPLETION_THRESHOLD_PERCENT
  const readerPath = getBookReaderPath(book)
  const formatLabel = book.format === 'pdf' ? 'PDF' : 'EPUB'

  const handleConfirmDelete = async () => {
    setDeleting(true)
    try {
      await onDelete(book)
    } finally {
      setDeleting(false)
      setConfirmingDelete(false)
    }
  }

  return (
    <div className="book-card-wrap">
      <Link to={readerPath} className="book-card-link">
        <BookCover
          title={book.title}
          author={book.author}
          coverUrl={coverUrl}
          seed={book.id}
        />
        <div className="book-info">
          <div className="book-meta-row">
            <span className={`book-format-badge book-format-${formatLabel.toLowerCase()}`}>
              {formatLabel}
            </span>
            {book.format === 'pdf' && book.extraction_status === 'no_text' && (
              <span className="book-format-badge book-format-warn" title={book.extraction_error ?? ''}>
                Scanned
              </span>
            )}
          </div>
          <h3 className="book-title" title={book.title}>
            {book.title}
          </h3>
          <p className="book-author" title={book.author ?? 'Unknown author'}>
            {book.author?.trim() || 'Unknown author'}
          </p>
          {hasProgress && (
            <div className="book-progress-row">
              <div className="archival-progress-track" aria-hidden="true">
                <div
                  className="archival-progress-fill"
                  style={{ width: `${Math.min(100, Math.max(0, progress!.progress_percent))}%` }}
                />
              </div>
              <span
                className={`archival-progress-value ${isCompleted ? 'book-progress-complete' : ''}`}
              >
                {isCompleted ? 'Done' : `${pct}%`}
              </span>
            </div>
          )}
        </div>
      </Link>
      <div className="book-card-actions">
        {isPodcastReady && (
          <Link
            to={`/podcast/${book.id}`}
            className="book-podcast-link"
            aria-label={`Open Podcast Studio for ${book.title}`}
          >
            <IconHeadphones size={13} />
            <span>Podcast Studio</span>
          </Link>
        )}
        {confirmingDelete ? (
          <div className="book-delete-confirm">
            <button
              type="button"
              className="book-delete-yes"
              onClick={() => void handleConfirmDelete()}
              disabled={deleting}
            >
              {deleting ? 'Removing…' : 'Remove'}
            </button>
            <button
              type="button"
              className="book-delete-cancel"
              onClick={() => setConfirmingDelete(false)}
              disabled={deleting}
            >
              Cancel
            </button>
          </div>
        ) : (
          <button
            type="button"
            className="book-delete-btn"
            onClick={() => setConfirmingDelete(true)}
            aria-label={`Delete ${book.title}`}
            title="Remove from library"
          >
            <IconTrash size={13} />
          </button>
        )}
      </div>
    </div>
  )
}

export function LibraryPage() {
  const { user, loading: authLoading, signOut } = useAuth()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const desktopSearchRef = useRef<HTMLInputElement | null>(null)
  const mobileSearchRef = useRef<HTMLInputElement | null>(null)
  const accountDesktopRef = useRef<HTMLDivElement | null>(null)
  const accountMobileRef = useRef<HTMLDivElement | null>(null)
  const dragDepthRef = useRef(0)

  const [signingOut, setSigningOut] = useState(false)
  const [accountMenuOpen, setAccountMenuOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [isDraggingFile, setIsDraggingFile] = useState(false)

  const [libraryAttempt, setLibraryAttempt] = useState(0)
  const [library, setLibrary] = useState<LibraryState>({ status: 'loading' })
  const [progressByBook, setProgressByBook] = useState<
    Record<string, ReadingProgress>
  >({})

  const [isUploading, setIsUploading] = useState(false)
  const [uploadingName, setUploadingName] = useState<string | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [uploadSuccess, setUploadSuccess] = useState<Book | null>(null)

  const activeUserId = user?.id ?? null

  // Fetch the signed-in user's books.
  useEffect(() => {
    if (authLoading || !activeUserId) {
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
              'Your session is missing or has expired. Please log in to view your library.',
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

  // Fetch actual saved progress for loaded books using the existing endpoint.
  useEffect(() => {
    if (library.status !== 'ready' || library.books.length === 0) {
      return
    }

    const controller = new AbortController()
    let active = true

    Promise.allSettled(
      library.books.map((book) =>
        fetchReadingProgress(book.id, controller.signal),
      ),
    ).then((results) => {
      if (!active) {
        return
      }
      const next: Record<string, ReadingProgress> = {}
      for (const result of results) {
        if (result.status === 'fulfilled') {
          next[result.value.book_id] = result.value
        }
      }
      setProgressByBook(next)
    })

    return () => {
      active = false
      controller.abort()
    }
  }, [library])

  // Close account menu on outside click or Escape key.
  useEffect(() => {
    if (!accountMenuOpen) {
      return
    }
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node
      if (
        !accountDesktopRef.current?.contains(target) &&
        !accountMobileRef.current?.contains(target)
      ) {
        setAccountMenuOpen(false)
      }
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setAccountMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [accountMenuOpen])

  const handleRetryLibrary = () => {
    setLibrary({ status: 'loading' })
    setProgressByBook({})
    setLibraryAttempt((previous) => previous + 1)
  }

  const handleOpenUpload = () => {
    setUploadError(null)
    setUploadSuccess(null)
    fileInputRef.current?.click()
  }

  const handleFocusSearch = () => {
    if (window.innerWidth <= 960) {
      mobileSearchRef.current?.focus()
    } else {
      desktopSearchRef.current?.focus()
    }
  }

  const handleSignOut = async () => {
    if (signingOut) {
      return
    }
    setSigningOut(true)
    setUploadSuccess(null)
    const { error } = await signOut()
    setSigningOut(false)
    setAccountMenuOpen(false)
    if (error) {
      setUploadError(error)
    } else {
      setLibrary({ status: 'loading' })
      setProgressByBook({})
      setSearchQuery('')
    }
  }

  const performUpload = useCallback(async (file: File) => {
    setIsUploading(true)
    setUploadingName(file.name)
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
          error instanceof Error ? error.message : 'Failed to upload book.'
        setUploadError(message)
      }
    } finally {
      setIsUploading(false)
      setUploadingName(null)
    }
  }, [])

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (file) {
      void performUpload(file)
    }
  }

  const handleDragEnter = (event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes('Files')) {
      return
    }
    event.preventDefault()
    dragDepthRef.current += 1
    setIsDraggingFile(true)
  }

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes('Files')) {
      return
    }
    event.preventDefault()
  }

  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    if (!event.dataTransfer.types.includes('Files')) {
      return
    }
    event.preventDefault()
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1)
    if (dragDepthRef.current === 0) {
      setIsDraggingFile(false)
    }
  }

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    dragDepthRef.current = 0
    setIsDraggingFile(false)
    if (isUploading) {
      return
    }
    const file = event.dataTransfer.files?.[0]
    if (!file) {
      return
    }
    const lower = file.name.toLowerCase()
    const isEpub = lower.endsWith('.epub') || file.type === 'application/epub+zip'
    const isPdf = lower.endsWith('.pdf') || file.type === 'application/pdf'
    if (!isEpub && !isPdf) {
      setUploadError('Please drop a valid .epub or .pdf file.')
      return
    }
    void performUpload(file)
  }

  const handleDeleteBook = useCallback(async (book: Book) => {
    setUploadError(null)
    try {
      await deleteBook(book.id)
      setLibrary((prev) =>
        prev.status === 'ready'
          ? { status: 'ready', books: prev.books.filter((item) => item.id !== book.id) }
          : prev,
      )
      setProgressByBook((prev) => {
        const next = { ...prev }
        delete next[book.id]
        return next
      })
      setUploadSuccess((prev) => (prev?.id === book.id ? null : prev))
    } catch (error: unknown) {
      setUploadError(
        error instanceof Error ? error.message : 'Failed to remove book from library.',
      )
    }
  }, [])

  const filteredBooks = useMemo(() => {
    if (library.status !== 'ready') {
      return []
    }
    const query = searchQuery.trim().toLowerCase()
    if (!query) {
      return library.books
    }
    return library.books.filter(
      (book) =>
        book.title.toLowerCase().includes(query) ||
        (book.author ?? '').toLowerCase().includes(query),
    )
  }, [library, searchQuery])

  // Choose the most recently read book that actually has saved progress.
  const continueEntry = useMemo(() => {
    if (library.status !== 'ready') {
      return null
    }
    const candidates = library.books
      .map((book) => ({ book, progress: progressByBook[book.id] }))
      .filter(
        (entry): entry is { book: Book; progress: ReadingProgress } =>
          Boolean(entry.progress?.has_progress),
      )

    if (candidates.length === 0) {
      return null
    }

    const byRecent = (
      a: { progress: ReadingProgress },
      b: { progress: ReadingProgress },
    ) => {
      const aTime = a.progress.updated_at ? Date.parse(a.progress.updated_at) : 0
      const bTime = b.progress.updated_at ? Date.parse(b.progress.updated_at) : 0
      return bTime - aTime
    }

    const inProgress = candidates
      .filter((entry) => entry.progress.progress_percent < COMPLETION_THRESHOLD_PERCENT)
      .sort(byRecent)

    return inProgress[0] ?? candidates.sort(byRecent)[0]
  }, [library, progressByBook])

  if (authLoading) {
    return (
      <div className="lib-auth-loading" role="status" aria-live="polite">
        <BrandMark size={28} />
        <span>Loading InkWhisper…</span>
      </div>
    )
  }

  if (!user) {
    return <LandingPage />
  }

  const initials = getInitials(user.email)
  const totalBooks = library.status === 'ready' ? library.books.length : 0
  const isSearching = searchQuery.trim().length > 0
  const countLabel =
    library.status === 'ready'
      ? isSearching
        ? `${filteredBooks.length} of ${totalBooks}`
        : `${totalBooks} ${totalBooks === 1 ? 'book' : 'books'}`
      : ''

  return (
    <div
      className="lib-shell"
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      <a href="#library-main" className="skip-link">
        Skip to library
      </a>

      <input
        ref={fileInputRef}
        type="file"
        accept=".epub,.pdf,application/epub+zip,application/pdf"
        className="visually-hidden"
        onChange={handleFileChange}
        disabled={isUploading}
      />

      {isDraggingFile && (
        <div className="lib-drop-overlay" aria-live="polite">
          <IconUpload size={32} />
          <p>Drop your book to add it</p>
          <span>Accepts .epub and .pdf files</span>
        </div>
      )}

      {/* Desktop compact navigation rail */}
      <aside className="lib-rail" aria-label="Workspace navigation">
        <div className="lib-rail-top">
          <Link to="/" aria-label="InkWhisper library">
            <BrandMark size={26} />
          </Link>

          <nav className="lib-rail-nav" aria-label="Primary actions">
            <button
              type="button"
              className="lib-rail-btn is-active"
              aria-current="page"
              aria-label="Library"
              title="Library"
              onClick={() => window.scrollTo({ top: 0, behavior: 'smooth' })}
            >
              <IconBookshelf size={19} />
            </button>
            <button
              type="button"
              className="lib-rail-btn"
              aria-label="Upload book (EPUB and PDF supported)"
              title="Upload book · EPUB and PDF supported"
              onClick={handleOpenUpload}
              disabled={isUploading}
            >
              <IconUpload size={18} />
            </button>
            <button
              type="button"
              className="lib-rail-btn"
              aria-label="Search library"
              title="Search library"
              onClick={handleFocusSearch}
            >
              <IconSearch size={18} />
            </button>
          </nav>
        </div>

        <div className="lib-rail-bottom" ref={accountDesktopRef}>
          <div className="lib-account-wrap">
            <button
              type="button"
              className="lib-avatar-btn"
              aria-label="Account menu"
              aria-expanded={accountMenuOpen}
              aria-haspopup="menu"
              onClick={() => setAccountMenuOpen((open) => !open)}
              title={user.email ?? 'Account'}
            >
              {initials}
            </button>

            {accountMenuOpen && (
              <div className="lib-account-menu" role="menu">
                <div className="lib-account-meta">
                  <span className="lib-account-label">SIGNED IN AS</span>
                  <span className="lib-account-email" title={user.email ?? ''}>
                    {user.email}
                  </span>
                </div>
                <button
                  type="button"
                  role="menuitem"
                  className="lib-account-action"
                  onClick={() => void handleSignOut()}
                  disabled={signingOut}
                >
                  <IconLogOut size={16} />
                  <span>{signingOut ? 'Signing out…' : 'Log out'}</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </aside>

      {/* Mobile compact header */}
      <header className="lib-mobile-header">
        <Link to="/" className="brand-lockup" aria-label="InkWhisper library">
          <BrandMark size={24} />
          <span>InkWhisper</span>
        </Link>

        <div className="lib-mobile-actions">
          <button
            type="button"
            className="btn btn--primary btn--sm"
            onClick={handleOpenUpload}
            disabled={isUploading}
            aria-label="Upload book (EPUB and PDF supported)"
            title="EPUB and PDF supported"
          >
            {isUploading ? (
              <span className="spinner" aria-hidden="true" />
            ) : (
              <IconUpload size={15} />
            )}
            <span className="lib-mobile-upload-label">
              {isUploading ? 'Uploading…' : 'Upload Book'}
            </span>
          </button>

          <div className="lib-account-wrap" ref={accountMobileRef}>
            <button
              type="button"
              className="lib-avatar-btn"
              aria-label="Account menu"
              aria-expanded={accountMenuOpen}
              aria-haspopup="menu"
              onClick={() => setAccountMenuOpen((open) => !open)}
            >
              {initials}
            </button>

            {accountMenuOpen && (
              <div
                className="lib-account-menu lib-account-menu--mobile"
                role="menu"
              >
                <div className="lib-account-meta">
                  <span className="lib-account-label">SIGNED IN AS</span>
                  <span className="lib-account-email" title={user.email ?? ''}>
                    {user.email}
                  </span>
                </div>
                <button
                  type="button"
                  role="menuitem"
                  className="lib-account-action"
                  onClick={() => void handleSignOut()}
                  disabled={signingOut}
                >
                  <IconLogOut size={16} />
                  <span>{signingOut ? 'Signing out…' : 'Log out'}</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </header>

      <div className="lib-main-col">
        {/* Desktop top bar */}
        <header className="lib-topbar">
          <div className="lib-search-wrap">
            <IconSearch size={16} className="lib-search-icon" />
            <input
              ref={desktopSearchRef}
              type="search"
              className="lib-search-input"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
              placeholder="Search by title or author…"
              aria-label="Search library"
            />
            {isSearching && (
              <button
                type="button"
                className="lib-search-clear"
                onClick={() => setSearchQuery('')}
                aria-label="Clear search"
              >
                <IconX size={14} />
              </button>
            )}
          </div>

          <div className="lib-topbar-right">
            {countLabel && (
              <span className="lib-count-meta" aria-live="polite">
                {countLabel}
              </span>
            )}
            <div className="lib-upload-control">
              <span className="lib-upload-hint" aria-hidden="true">
                EPUB &amp; PDF supported
              </span>
              <button
                type="button"
                className="btn btn--primary"
                onClick={handleOpenUpload}
                disabled={isUploading}
                title="EPUB and PDF supported"
              >
                {isUploading ? (
                  <span className="spinner" aria-hidden="true" />
                ) : (
                  <IconUpload size={16} />
                )}
                <span>{isUploading ? 'Uploading…' : 'Upload Book'}</span>
              </button>
            </div>
          </div>
        </header>

        <main id="library-main" className="lib-content">
          {/* Status alerts */}
          {(isUploading || uploadError || uploadSuccess) && (
            <div className="lib-alerts">
              {isUploading && (
                <div className="alert alert--info" role="status">
                  <div className="alert-body">
                    <span className="spinner" aria-hidden="true" />
                    <span>
                      Uploading{' '}
                      <strong>{uploadingName ?? 'your book'}</strong> to your
                      library…
                    </span>
                  </div>
                </div>
              )}

              {uploadError && (
                <div className="alert alert--error" role="alert">
                  <div className="alert-body">
                    <IconAlert size={16} />
                    <span>{uploadError}</span>
                  </div>
                  <button
                    type="button"
                    className="alert-dismiss"
                    onClick={() => setUploadError(null)}
                    aria-label="Dismiss upload error"
                  >
                    <IconX size={15} />
                  </button>
                </div>
              )}

              {uploadSuccess && (
                <div className="alert alert--ok" role="status">
                  <div className="alert-body">
                    <IconCheck size={16} />
                    <span>
                      Added <strong>{uploadSuccess.title}</strong> to your
                      library.{' '}
                      <Link
                        to={getBookReaderPath(uploadSuccess)}
                        className="alert-inline-link"
                      >
                        Open book
                      </Link>
                    </span>
                  </div>
                  <button
                    type="button"
                    className="alert-dismiss"
                    onClick={() => setUploadSuccess(null)}
                    aria-label="Dismiss upload notice"
                  >
                    <IconX size={15} />
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Heading */}
          <div className="lib-heading-row">
            <h1 className="lib-page-title">Your library</h1>
            {countLabel && (
              <span className="lib-count-meta lib-mobile-search">
                {countLabel}
              </span>
            )}
          </div>

          {/* Mobile search input */}
          <div className="lib-mobile-search">
            <div className="lib-search-wrap">
              <IconSearch size={16} className="lib-search-icon" />
              <input
                ref={mobileSearchRef}
                type="search"
                className="lib-search-input"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder="Search by title or author…"
                aria-label="Search library"
              />
              {isSearching && (
                <button
                  type="button"
                  className="lib-search-clear"
                  onClick={() => setSearchQuery('')}
                  aria-label="Clear search"
                >
                  <IconX size={14} />
                </button>
              )}
            </div>
          </div>

          {/* Continue Reading feature (only shown when real saved progress exists) */}
          {library.status === 'ready' && continueEntry && !isSearching && (
            <section
              className="continue-section"
              aria-labelledby="continue-heading"
            >
              <div className="section-label-row">
                <h2 id="continue-heading" className="section-label">
                  Continue reading
                </h2>
                {formatLastRead(continueEntry.progress.updated_at) && (
                  <span className="section-sublabel">
                    Last read{' '}
                    {formatLastRead(continueEntry.progress.updated_at)}
                  </span>
                )}
              </div>

              <article className="continue-card">
                <Link
                  to={getBookReaderPath(continueEntry.book)}
                  className="continue-cover-link"
                  aria-label={`Open ${continueEntry.book.title}`}
                >
                  <BookCover
                    title={continueEntry.book.title}
                    author={continueEntry.book.author}
                    coverUrl={getBookCoverUrl(continueEntry.book)}
                    seed={continueEntry.book.id}
                    size="lg"
                  />
                </Link>

                <div className="continue-details">
                  <div className="continue-meta-line">
                    <span
                      className={`continue-status-tag ${
                        continueEntry.progress.progress_percent >=
                        COMPLETION_THRESHOLD_PERCENT
                          ? 'is-done'
                          : ''
                      }`}
                    >
                      {continueEntry.progress.progress_percent >=
                      COMPLETION_THRESHOLD_PERCENT
                        ? 'Finished'
                        : 'In progress'}
                    </span>
                    <span>&middot;</span>
                    <span>
                      {Math.round(continueEntry.progress.progress_percent)}%
                      read
                    </span>
                  </div>

                  <h3 className="continue-title">
                    {continueEntry.book.title}
                  </h3>
                  <p className="continue-author">
                    {continueEntry.book.author?.trim() || 'Unknown author'}
                  </p>

                  <div className="continue-progress-block">
                    <div className="archival-progress">
                      <div
                        className="archival-progress-track"
                        aria-hidden="true"
                      >
                        <div
                          className="archival-progress-fill"
                          style={{
                            width: `${Math.min(
                              100,
                              Math.max(
                                0,
                                continueEntry.progress.progress_percent,
                              ),
                            )}%`,
                          }}
                        />
                      </div>
                      <span className="archival-progress-value">
                        {Math.round(continueEntry.progress.progress_percent)}%
                      </span>
                    </div>
                  </div>

                  <div className="continue-actions">
                    <Link
                      to={getBookReaderPath(continueEntry.book)}
                      className="btn btn--primary"
                    >
                      <IconBookOpen size={16} />
                      <span>
                        {continueEntry.progress.progress_percent >=
                        COMPLETION_THRESHOLD_PERCENT
                          ? 'Open book'
                          : 'Resume reading'}
                      </span>
                      <IconArrowRight size={15} />
                    </Link>
                  </div>
                </div>
              </article>
            </section>
          )}

          {/* Loading state */}
          {library.status === 'loading' && (
            <section aria-label="Loading library" aria-busy="true">
              <div className="shelf-grid">
                {Array.from({ length: 6 }).map((_, index) => (
                  <div key={index} className="skeleton-card" aria-hidden="true">
                    <div className="skeleton-box skeleton-cover" />
                    <div className="skeleton-box skeleton-line" />
                    <div className="skeleton-box skeleton-line skeleton-line--short" />
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* Unauthorized state */}
          {library.status === 'unauthorized' && (
            <section className="lib-state lib-state--solid" role="alert">
              <div className="lib-state-icon">
                <IconAlert size={20} />
              </div>
              <h2>Sign in required</h2>
              <p>{library.message}</p>
              <div className="lib-state-actions">
                <Link to="/login" className="btn btn--primary">
                  Log in
                </Link>
                <button
                  type="button"
                  className="btn btn--outline"
                  onClick={handleRetryLibrary}
                >
                  Retry
                </button>
              </div>
            </section>
          )}

          {/* Error state */}
          {library.status === 'error' && (
            <section className="lib-state lib-state--solid" role="alert">
              <div className="lib-state-icon">
                <IconAlert size={20} />
              </div>
              <h2>Library unavailable</h2>
              <p>{library.message}</p>
              <div className="lib-state-actions">
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={handleRetryLibrary}
                >
                  Retry
                </button>
              </div>
            </section>
          )}

          {/* Empty library state */}
          {library.status === 'ready' && library.books.length === 0 && (
            <section className="lib-state" aria-labelledby="empty-shelf-title">
              <div className="lib-state-icon">
                <IconBookshelf size={20} />
              </div>
              <h2 id="empty-shelf-title">Your shelf is empty</h2>
              <p>
                Upload an EPUB or PDF file — or drop one anywhere on this page —
                to start reading with saved progress, recaps, and book chat.
              </p>
              <span className="lib-empty-formats">
                EPUB and text-based PDF supported
              </span>
              <div className="lib-state-actions">
                <button
                  type="button"
                  className="btn btn--primary btn--lg"
                  onClick={handleOpenUpload}
                  disabled={isUploading}
                  title="EPUB and PDF supported"
                >
                  <IconUpload size={16} />
                  <span>
                    {isUploading ? 'Uploading…' : 'Upload your first book'}
                  </span>
                </button>
              </div>
            </section>
          )}

          {/* Search empty state */}
          {library.status === 'ready' &&
            library.books.length > 0 &&
            filteredBooks.length === 0 && (
              <section className="lib-state lib-state--solid">
                <div className="lib-state-icon">
                  <IconSearch size={20} />
                </div>
                <h2>No matching books</h2>
                <p>
                  Nothing in your library matches &ldquo;{searchQuery.trim()}
                  &rdquo;.
                </p>
                <div className="lib-state-actions">
                  <button
                    type="button"
                    className="btn btn--outline"
                    onClick={() => setSearchQuery('')}
                  >
                    Clear search
                  </button>
                </div>
              </section>
            )}

          {/* Book shelf grid */}
          {library.status === 'ready' && filteredBooks.length > 0 && (
            <section aria-labelledby="shelf-heading">
              <div className="section-label-row">
                <h2 id="shelf-heading" className="section-label">
                  {isSearching ? 'Search results' : 'All books'}
                </h2>
              </div>

              <div className="shelf-grid">
                {filteredBooks.map((book) => (
                  <BookCard
                    key={book.id}
                    book={book}
                    progress={progressByBook[book.id]}
                    onDelete={handleDeleteBook}
                  />
                ))}
              </div>
            </section>
          )}
        </main>
      </div>
    </div>
  )
}
