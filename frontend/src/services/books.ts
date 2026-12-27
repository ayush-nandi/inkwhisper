import { supabase } from '../lib/supabase'
import { getApiBaseUrl } from './health'

async function authenticatedFetch(
  input: string,
  init: RequestInit = {},
): Promise<Response> {
  const headers = new Headers(init.headers)
  if (supabase) {
    try {
      const { data } = await supabase.auth.getSession()
      const accessToken = data.session?.access_token
      if (accessToken && !headers.has('Authorization')) {
        headers.set('Authorization', `Bearer ${accessToken}`)
      }
    } catch {
      // Proceed without Authorization header; backend enforces auth when required.
    }
  }
  return fetch(input, { ...init, headers })
}

export interface Book {
  id: string
  title: string
  author: string | null
  original_filename: string
  cover_url: string | null
  created_at: string
  updated_at: string
}

export interface ReadingProgress {
  book_id: string
  has_progress: boolean
  cfi: string | null
  chapter_href: string | null
  progress_percent: number
  updated_at: string | null
}

export interface ReadingProgressUpdate {
  cfi: string
  chapter_href: string | null
  progress_percent: number
}

export interface RecapResponse {
  book_id: string
  title: string
  recap: string
  cfi: string
  chapter_href: string
  progress_percent: number
  chunk_count: number
  characters_processed: number
  generated_at: string
}

export interface RecapAudioRequest {
  text: string
  cfi: string
}

export interface FullBookRecapResponse {
  book_id: string
  title: string
  overall_story: string
  major_events: string[]
  character_development: string
  themes: string[]
  ending: string
  narration_text: string
  chapters_included: number
  chunk_count: number
  characters_processed: number
  cached: boolean
  generated_at: string
}

export interface FullBookRecapAudioResponse {
  book_id: string
  audio_url: string
  content_type: string
  expires_in: number | null
  expires_at: string | null
  cached: boolean
  size_bytes: number | null
}

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function readErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (
      typeof body === 'object' &&
      body !== null &&
      'detail' in body &&
      typeof (body as { detail: unknown }).detail === 'string'
    ) {
      return (body as { detail: string }).detail
    }
  } catch {
    // Fall back to generic message when body is not JSON.
  }
  return fallback
}

export function getBookCoverUrl(book: Book): string | null {
  if (!book.cover_url) {
    return null
  }
  if (/^https?:\/\//i.test(book.cover_url)) {
    return book.cover_url
  }
  const normalizedPath = book.cover_url.startsWith('/')
    ? book.cover_url
    : `/${book.cover_url}`
  return `${getApiBaseUrl()}${normalizedPath}`
}

export function getBookFileUrl(bookId: string): string {
  return `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/file`
}

export async function fetchBooks(signal?: AbortSignal): Promise<Book[]> {
  const response = await authenticatedFetch(`${getApiBaseUrl()}/api/v1/books`, {
    method: 'GET',
    headers: {
      Accept: 'application/json',
    },
    signal,
  })

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to load library (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  const data: unknown = await response.json()
  if (!Array.isArray(data)) {
    throw new Error('Received an unexpected library response format.')
  }

  return data as Book[]
}

export async function fetchBook(
  bookId: string,
  signal?: AbortSignal,
): Promise<Book> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      response.status === 404
        ? 'Book not found.'
        : `Failed to load book (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as Book
}

export async function fetchBookFile(
  bookId: string,
  signal?: AbortSignal,
): Promise<ArrayBuffer> {
  const response = await authenticatedFetch(getBookFileUrl(bookId), {
    method: 'GET',
    signal,
  })

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      response.status === 404
        ? 'Book file not found.'
        : `Failed to download book file (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return response.arrayBuffer()
}

export async function uploadBook(file: File): Promise<Book> {
  const formData = new FormData()
  formData.append('file', file)

  const response = await authenticatedFetch(`${getApiBaseUrl()}/api/v1/books`, {
    method: 'POST',
    body: formData,
  })

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Upload failed (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as Book
}

export async function fetchReadingProgress(
  bookId: string,
  signal?: AbortSignal,
): Promise<ReadingProgress> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/progress`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to load reading progress (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as ReadingProgress
}

export async function saveReadingProgress(
  bookId: string,
  payload: ReadingProgressUpdate,
  keepalive = false,
  signal?: AbortSignal,
): Promise<ReadingProgress> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/progress`,
    {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(payload),
      keepalive,
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to save reading progress (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as ReadingProgress
}

export async function generateRecap(
  bookId: string,
  signal?: AbortSignal,
): Promise<RecapResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/recap`,
    {
      method: 'POST',
      headers: {
        Accept: 'application/json',
      },
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to generate recap (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as RecapResponse
}

export async function generateRecapAudio(
  bookId: string,
  payload: RecapAudioRequest,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/recap/audio`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'audio/wav',
      },
      body: JSON.stringify(payload),
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to generate voice recap (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  const contentType = response.headers.get('content-type') ?? ''
  if (!contentType.includes('audio/')) {
    throw new Error('Server returned an unexpected audio response format.')
  }

  const blob = await response.blob()
  if (blob.size === 0) {
    throw new Error('Received empty audio data for this recap.')
  }

  return blob
}

export async function generateFullBookRecap(
  bookId: string,
  signal?: AbortSignal,
): Promise<FullBookRecapResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/recap/full`,
    {
      method: 'POST',
      headers: {
        Accept: 'application/json',
      },
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to generate full-book recap (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as FullBookRecapResponse
}

export async function generateFullBookRecapAudio(
  bookId: string,
  payload: RecapAudioRequest,
  signal?: AbortSignal,
): Promise<FullBookRecapAudioResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/recap/full/audio`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(payload),
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to generate full-book voice recap (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  const data = (await response.json()) as FullBookRecapAudioResponse
  if (!data.audio_url || typeof data.audio_url !== 'string') {
    throw new Error('Server did not return a valid audio playback URL.')
  }

  // Keep absolute signed URLs (Supabase) untouched; resolve relative URLs (local dev).
  const resolvedUrl = /^https?:\/\//i.test(data.audio_url)
    ? data.audio_url
    : `${getApiBaseUrl()}${data.audio_url.startsWith('/') ? data.audio_url : `/${data.audio_url}`}`

  return {
    ...data,
    audio_url: resolvedUrl,
  }
}

export interface ChatSourceReference {
  chapter_title: string | null
  chapter_href: string
  excerpt: string
  spine_index: number
  chunk_index: number
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  sources: ChatSourceReference[]
  boundary_chapter_href: string | null
  boundary_progress_percent: number | null
  boundary_is_completed: boolean
  created_at: string
}

export interface ChatHistoryResponse {
  book_id: string
  conversation_id: string | null
  messages: ChatMessage[]
  is_completed: boolean
  has_progress: boolean
  retrieval_mode: string
  index_status: string
  chunk_count: number
}

export interface ChatResponse {
  book_id: string
  conversation_id: string
  user_message: ChatMessage
  assistant_message: ChatMessage
  is_completed: boolean
  boundary_cfi: string
  boundary_chapter_href: string | null
  boundary_progress_percent: number
  retrieval_mode: string
  passages_used: number
  history_messages_used: number
}

export interface ChatClearResponse {
  book_id: string
  deleted_messages: number
}

export async function fetchChatHistory(
  bookId: string,
  signal?: AbortSignal,
): Promise<ChatHistoryResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/chat/history`,
    {
      method: 'GET',
      headers: {
        Accept: 'application/json',
      },
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to load chat history (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as ChatHistoryResponse
}

export async function sendChatMessage(
  bookId: string,
  question: string,
  signal?: AbortSignal,
): Promise<ChatResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/chat`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ question }),
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to send message (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as ChatResponse
}

export async function clearChatHistory(
  bookId: string,
  signal?: AbortSignal,
): Promise<ChatClearResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/chat/history`,
    {
      method: 'DELETE',
      headers: {
        Accept: 'application/json',
      },
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to clear chat history (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as ChatClearResponse
}
