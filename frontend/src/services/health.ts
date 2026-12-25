export interface HealthResponse {
  status: string
  service: string
}

const DEFAULT_API_BASE_URL = 'http://localhost:8000'

export function getApiBaseUrl(): string {
  const configuredUrl = import.meta.env.VITE_API_BASE_URL?.trim()
  const baseUrl = configuredUrl || DEFAULT_API_BASE_URL
  return baseUrl.replace(/\/+$/, '')
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const url = `${getApiBaseUrl()}/api/v1/health`
  const response = await fetch(url, {
    method: 'GET',
    headers: {
      Accept: 'application/json',
    },
    signal,
  })

  if (!response.ok) {
    throw new Error(`Health check failed with status ${response.status}.`)
  }

  const data: unknown = await response.json()
  if (
    typeof data !== 'object' ||
    data === null ||
    typeof (data as HealthResponse).status !== 'string' ||
    typeof (data as HealthResponse).service !== 'string'
  ) {
    throw new Error('Received an unexpected health check response format.')
  }

  return data as HealthResponse
}
