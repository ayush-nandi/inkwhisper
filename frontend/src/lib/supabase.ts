import { createClient, type SupabaseClient } from '@supabase/supabase-js'

const supabaseUrl = import.meta.env.VITE_SUPABASE_URL?.trim() ?? ''
const supabasePublishableKey =
  import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY?.trim() ?? ''

const missingEnvVars: string[] = []
if (!supabaseUrl) {
  missingEnvVars.push('VITE_SUPABASE_URL')
}
if (!supabasePublishableKey) {
  missingEnvVars.push('VITE_SUPABASE_PUBLISHABLE_KEY')
}

export const isSupabaseConfigured = missingEnvVars.length === 0

export const supabaseConfigError: string | null = isSupabaseConfigured
  ? null
  : `Supabase Auth is not configured. Missing: ${missingEnvVars.join(', ')}.`

/**
 * Shared Supabase browser client using only the public publishable key.
 * Returns null when frontend auth environment variables are not configured so
 * existing unauthenticated views continue to load without crashing.
 */
export const supabase: SupabaseClient | null = isSupabaseConfigured
  ? createClient(supabaseUrl, supabasePublishableKey, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: true,
      },
    })
  : null
