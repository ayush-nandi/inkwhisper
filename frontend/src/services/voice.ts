import { ApiError, authenticatedFetch } from './books'
import { getApiBaseUrl } from './health'

export interface VoiceSessionTokenResponse {
  livekit_url: string
  access_token: string
  room_name: string
  session_id: string
  book_id: string
  response_language: string
  speaker: string
  expires_in_seconds: number
  max_session_seconds: number
  idle_timeout_seconds: number
}

export async function requestVoiceSessionToken(
  bookId: string,
  signal?: AbortSignal,
): Promise<VoiceSessionTokenResponse> {
  const response = await authenticatedFetch(
    `${getApiBaseUrl()}/api/v1/books/${encodeURIComponent(bookId)}/voice/token`,
    {
      method: 'POST',
      headers: {
        Accept: 'application/json',
      },
      signal,
    },
  )

  if (!response.ok) {
    let message = `Could not start Live Voice (status ${response.status}).`
    try {
      const data: unknown = await response.json()
      if (data && typeof data === 'object' && 'detail' in data) {
        const detail = (data as { detail?: unknown }).detail
        if (typeof detail === 'string' && detail.trim()) {
          message = detail
        }
      }
    } catch {
      // Fall back to default message.
    }
    throw new ApiError(message, response.status)
  }

  return (await response.json()) as VoiceSessionTokenResponse
}
