import { ApiError, authenticatedFetch } from './books'
import { getApiBaseUrl } from './health'

export type PodcastDurationPreset = 'short' | 'medium' | 'long'
export type PodcastHostRole = 'host_a' | 'host_b'
export type PodcastStage = 'none' | 'scripting' | 'synthesizing' | 'finalizing'

export interface PodcastHostOption {
  role: PodcastHostRole
  name: string
  personality: string
  speaker: string
}

export interface PodcastLanguageOption {
  code: string
  english_name: string
  native_name: string
  host_pair_key: string
  hosts: PodcastHostOption[]
}

export interface PodcastOptionsResponse {
  book_id: string
  book_title: string
  book_author: string | null
  book_format?: 'epub' | 'pdf'
  eligible: boolean
  progress_percent: number
  required_percent: number
  default_language_code: string
  languages: PodcastLanguageOption[]
}

export interface PodcastHostSummary {
  role: PodcastHostRole
  name: string
  speaker: string
}

export interface PodcastEpisodeStatus {
  episode_id: string
  book_id: string
  status: string
  failed_stage: string | null
  title: string | null
  duration_preset: PodcastDurationPreset
  language_code: string
  host_pair_key: string
  hosts: PodcastHostSummary[]
  audio_format: string
  progress_current: number
  progress_total: number
  estimated_duration_seconds: number | null
  duration_seconds: number | null
  size_bytes: number | null
  error_message: string | null
  attempt_count: number
  needs_more_processing: boolean
  reused_existing: boolean
  created_at: string
  updated_at: string
  completed_at: string | null
}

export interface PodcastEpisodeAdvanceResponse {
  episode: PodcastEpisodeStatus
  stage_executed: PodcastStage
  needs_more_processing: boolean
  processed_segments: number
  reused_cached_parts: number
  synthesized_parts: number
}

export interface PodcastPlaybackPart {
  index: number
  audio_url: string
  duration_seconds: number
  size_bytes: number
  expires_in: number | null
  expires_at: string | null
}

export interface PodcastPlaybackSegment {
  segment_index: number
  act_index: number
  section_title: string
  host_role: PodcastHostRole
  host_name: string
  speaker_id: string
  text: string
  start_offset_seconds: number
  duration_seconds: number
  size_bytes: number
  parts: PodcastPlaybackPart[]
}

export interface PodcastPlaybackAct {
  act_index: number
  title: string
  summary: string | null
  start_offset_seconds: number
  duration_seconds: number
  segment_indices: number[]
}

export interface PodcastPlaybackResponse {
  episode_id: string
  book_id: string
  title: string | null
  description: string | null
  duration_preset: PodcastDurationPreset
  language_code: string
  host_pair_key: string
  hosts: PodcastHostSummary[]
  audio_format: string
  estimated_duration_seconds: number | null
  duration_seconds: number
  size_bytes: number
  segment_count: number
  part_count: number
  acts: PodcastPlaybackAct[]
  segments: PodcastPlaybackSegment[]
  storage_mode: 'signed_url' | 'authenticated_stream'
  expires_in: number | null
  expires_at: string | null
}

function apiUrl(path: string): string {
  const base = getApiBaseUrl()
  if (path.startsWith('http://') || path.startsWith('https://')) {
    return path
  }
  return `${base}${path}`
}

async function parseErrorDetail(response: Response, fallback: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body.detail === 'string' && body.detail.trim()) {
      return body.detail
    }
  } catch {
    // ignore JSON error
  }
  return fallback
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {},
  fallbackError = 'Request failed.',
): Promise<T> {
  const response = await authenticatedFetch(apiUrl(path), init)
  if (!response.ok) {
    const message = await parseErrorDetail(response, fallbackError)
    throw new ApiError(message, response.status)
  }
  return (await response.json()) as T
}

export function resolvePodcastAudioUrl(audioUrl: string): string {
  if (audioUrl.startsWith('http://') || audioUrl.startsWith('https://')) {
    return audioUrl
  }
  return apiUrl(audioUrl)
}

export async function fetchPodcastOptions(bookId: string): Promise<PodcastOptionsResponse> {
  return requestJson<PodcastOptionsResponse>(
    `/api/v1/books/${bookId}/podcasts/options`,
    {},
    'Could not load Podcast Studio options.',
  )
}

export async function fetchPodcastEpisodes(bookId: string): Promise<PodcastEpisodeStatus[]> {
  return requestJson<PodcastEpisodeStatus[]>(
    `/api/v1/books/${bookId}/podcasts`,
    {},
    'Could not load podcast episodes.',
  )
}

export async function createOrGetPodcastEpisode(
  bookId: string,
  payload: { duration_preset: PodcastDurationPreset; language_code: string },
): Promise<PodcastEpisodeStatus> {
  return requestJson<PodcastEpisodeStatus>(
    `/api/v1/books/${bookId}/podcasts`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    'Could not start podcast episode.',
  )
}

export async function fetchPodcastEpisodeStatus(
  bookId: string,
  episodeId: string,
): Promise<PodcastEpisodeStatus> {
  return requestJson<PodcastEpisodeStatus>(
    `/api/v1/books/${bookId}/podcasts/${episodeId}`,
    {},
    'Could not check episode progress.',
  )
}

export async function advancePodcastEpisode(
  bookId: string,
  episodeId: string,
  limits: { max_segments?: number; max_subchunks?: number } = {},
): Promise<PodcastEpisodeAdvanceResponse> {
  return requestJson<PodcastEpisodeAdvanceResponse>(
    `/api/v1/books/${bookId}/podcasts/${episodeId}/advance`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        max_segments: limits.max_segments ?? 3,
        max_subchunks: limits.max_subchunks ?? 6,
      }),
    },
    'Could not advance podcast generation.',
  )
}

export async function fetchPodcastPlayback(
  bookId: string,
  episodeId: string,
): Promise<PodcastPlaybackResponse> {
  return requestJson<PodcastPlaybackResponse>(
    `/api/v1/books/${bookId}/podcasts/${episodeId}/playback`,
    {},
    'Could not load episode playback data.',
  )
}

export async function fetchAuthenticatedAudioBlob(audioUrl: string): Promise<string> {
  const response = await authenticatedFetch(resolvePodcastAudioUrl(audioUrl))
  if (!response.ok) {
    throw new ApiError('Could not stream audio segment.', response.status)
  }
  const blob = await response.blob()
  return URL.createObjectURL(blob)
}
