import { supabase } from '../lib/supabase'
import { getApiBaseUrl } from './health'

export async function authenticatedFetch(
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

export interface SupportedLanguage {
  code: string
  english_name: string
  native_name: string
  tts_supported: boolean
  llm_supported: boolean
}

export const FALLBACK_SUPPORTED_LANGUAGES: SupportedLanguage[] = [
  { code: 'en-IN', english_name: 'English', native_name: 'English', tts_supported: true, llm_supported: true },
  { code: 'hi-IN', english_name: 'Hindi', native_name: 'हिन्दी', tts_supported: true, llm_supported: true },
  { code: 'bn-IN', english_name: 'Bengali', native_name: 'বাংলা', tts_supported: true, llm_supported: true },
  { code: 'gu-IN', english_name: 'Gujarati', native_name: 'ગુજરાતી', tts_supported: true, llm_supported: true },
  { code: 'kn-IN', english_name: 'Kannada', native_name: 'ಕನ್ನಡ', tts_supported: true, llm_supported: true },
  { code: 'ml-IN', english_name: 'Malayalam', native_name: 'മലയാളം', tts_supported: true, llm_supported: true },
  { code: 'mr-IN', english_name: 'Marathi', native_name: 'मराठी', tts_supported: true, llm_supported: true },
  { code: 'od-IN', english_name: 'Odia', native_name: 'ଓଡ଼ିଆ', tts_supported: true, llm_supported: true },
  { code: 'pa-IN', english_name: 'Punjabi', native_name: 'ਪੰਜਾਬੀ', tts_supported: true, llm_supported: true },
  { code: 'ta-IN', english_name: 'Tamil', native_name: 'தமிழ்', tts_supported: true, llm_supported: true },
  { code: 'te-IN', english_name: 'Telugu', native_name: 'తెలుగు', tts_supported: true, llm_supported: true },
]

export type BookFormat = 'epub' | 'pdf'
export type ExtractionStatus = 'ready' | 'no_text' | 'failed'

export interface Book {
  id: string
  title: string
  author: string | null
  format?: BookFormat
  page_count?: number | null
  extraction_status?: ExtractionStatus
  extraction_error?: string | null
  original_filename: string
  cover_url: string | null
  detected_language?: string | null
  language?: string
  language_detection_source?: string | null
  created_at: string
  updated_at: string
}

export function getBookReaderPath(book: Pick<Book, 'id' | 'format'>): string {
  return book.format === 'pdf' ? `/pdf/${book.id}` : `/reader/${book.id}`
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
  language_code?: string
  message_id?: string | null
  generated_at: string
}

export interface RecapAudioRequest {
  text: string
  cfi?: string | null
  language_code?: string | null
  message_id?: string | null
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
  language_code?: string
  message_id?: string | null
  generated_at: string
}

export interface FullBookRecapAudioResponse {
  book_id: string
  audio_url: string
  content_type: string
  language_code?: string
  speaker?: string | null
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

export async function deleteBook(bookId: string): Promise<void> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}`,
    { method: 'DELETE' },
  )
  if (!response.ok && response.status !== 204) {
    const message = await readErrorMessage(
      response,
      `Failed to delete book (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }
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

export async function fetchSupportedLanguages(
  signal?: AbortSignal,
): Promise<SupportedLanguage[]> {
  try {
    const response = await fetch(`${getApiBaseUrl()}/api/v1/languages`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal,
    })
    if (!response.ok) {
      return FALLBACK_SUPPORTED_LANGUAGES
    }
    const data: unknown = await response.json()
    if (Array.isArray(data) && data.length > 0) {
      return data as SupportedLanguage[]
    }
  } catch {
    // Fall back to canonical static list if offline.
  }
  return FALLBACK_SUPPORTED_LANGUAGES
}

export async function updateBookLanguage(
  bookId: string,
  language: string,
  signal?: AbortSignal,
): Promise<Book> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/language`,
    {
      method: 'PATCH',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ language }),
      signal,
    },
  )
  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to update book language (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }
  return (await response.json()) as Book
}

export async function generateRecap(
  bookId: string,
  signal?: AbortSignal,
  languageCode?: string,
): Promise<RecapResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/recap`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(languageCode ? { language_code: languageCode } : {}),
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
  languageCode?: string,
): Promise<FullBookRecapResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/recap/full`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(languageCode ? { language_code: languageCode } : {}),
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

export type ChatMessageType =
  | 'chat'
  | 'recap_partial'
  | 'recap_full'
  | 'passage_question'

export type PassageAction = 'explain' | 'translate' | 'clarify' | 'custom'

export interface PassageContext {
  text: string
  action?: PassageAction
  chapter_href?: string | null
  cfi?: string | null
}

export interface RecapAudioMetadata {
  language_code?: string
  speaker?: string | null
  cache_hash?: string
  content_type?: string
  size_bytes?: number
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
  message_type?: ChatMessageType
  language_code?: string | null
  content: string
  metadata?: Record<string, unknown> | null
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
  book_language?: string
  response_language?: string
  retrieval_mode: string
  index_status: string
  chunk_count: number
}

export interface ChatPreferencesResponse {
  book_id: string
  conversation_id: string
  book_language: string
  response_language: string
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
  response_language?: string
  retrieval_mode: string
  passages_used: number
  history_messages_used: number
}

export interface ChatClearResponse {
  book_id: string
  deleted_messages: number
}

export function getCachedRecapAudioUrl(bookId: string, cacheHash: string): string {
  return `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/recap/full/audio/${encodeURIComponent(cacheHash)}`
}

export async function updateChatPreferences(
  bookId: string,
  responseLanguage: string,
  signal?: AbortSignal,
): Promise<ChatPreferencesResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/chat/preferences`,
    {
      method: 'PATCH',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify({ response_language: responseLanguage }),
      signal,
    },
  )

  if (!response.ok) {
    const message = await readErrorMessage(
      response,
      `Failed to update language preference (status ${response.status}).`,
    )
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as ChatPreferencesResponse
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
  options?: {
    languageCode?: string
    passage?: PassageContext | null
  },
): Promise<ChatResponse> {
  const body: Record<string, unknown> = { question }
  if (options?.languageCode) {
    body.language_code = options.languageCode
  }
  if (options?.passage) {
    body.passage = options.passage
  }

  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/chat`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
      },
      body: JSON.stringify(body),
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
