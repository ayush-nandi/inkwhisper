import type { Session, User } from '@supabase/supabase-js'
import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import {
  isSupabaseConfigured,
  supabase,
  supabaseConfigError,
} from '../lib/supabase'
import {
  AuthContext,
  type AuthActionResult,
  type AuthContextValue,
  type SignUpResult,
} from './authContext'

function getAuthErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message.trim()) {
    return err.message.trim()
  }
  return fallback
}

interface AuthProviderProps {
  children: ReactNode
}

export function AuthProvider({ children }: AuthProviderProps) {
  const [session, setSession] = useState<Session | null>(null)
  const [user, setUser] = useState<User | null>(null)
  const [loading, setLoading] = useState<boolean>(isSupabaseConfigured)
  const [error, setError] = useState<string | null>(supabaseConfigError)

  useEffect(() => {
    if (!supabase) {
      return
    }

    let active = true

    supabase.auth
      .getSession()
      .then(({ data, error: sessionError }) => {
        if (!active) {
          return
        }
        if (sessionError) {
          setError(sessionError.message)
          setSession(null)
          setUser(null)
        } else {
          setSession(data.session)
          setUser(data.session?.user ?? null)
          setError(null)
        }
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (!active) {
          return
        }
        setError(getAuthErrorMessage(err, 'Failed to restore auth session.'))
        setSession(null)
        setUser(null)
        setLoading(false)
      })

    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      if (!active) {
        return
      }
      setSession(nextSession)
      setUser(nextSession?.user ?? null)
      setLoading(false)
    })

    return () => {
      active = false
      subscription.unsubscribe()
    }
  }, [])

  const signUp = useCallback(
    async (email: string, password: string): Promise<SignUpResult> => {
      if (!supabase) {
        const message =
          supabaseConfigError ?? 'Supabase Auth is not configured.'
        setError(message)
        return {
          user: null,
          session: null,
          needsEmailConfirmation: false,
          error: message,
        }
      }

      setError(null)
      try {
        const { data, error: signUpError } = await supabase.auth.signUp({
          email,
          password,
        })
        if (signUpError) {
          setError(signUpError.message)
          return {
            user: null,
            session: null,
            needsEmailConfirmation: false,
            error: signUpError.message,
          }
        }

        const nextUser = data.user ?? null
        const nextSession = data.session ?? null
        // Supabase returns a user without a session when email confirmation is enabled.
        const needsEmailConfirmation = Boolean(nextUser && !nextSession)

        if (nextSession) {
          setSession(nextSession)
          setUser(nextUser)
        }

        return {
          user: nextUser,
          session: nextSession,
          needsEmailConfirmation,
          error: null,
        }
      } catch (err: unknown) {
        const message = getAuthErrorMessage(err, 'Sign up failed.')
        setError(message)
        return {
          user: null,
          session: null,
          needsEmailConfirmation: false,
          error: message,
        }
      }
    },
    [],
  )

  const signIn = useCallback(
    async (email: string, password: string): Promise<AuthActionResult> => {
      if (!supabase) {
        const message =
          supabaseConfigError ?? 'Supabase Auth is not configured.'
        setError(message)
        return { error: message }
      }

      setError(null)
      try {
        const { error: signInError } = await supabase.auth.signInWithPassword({
          email,
          password,
        })
        if (signInError) {
          setError(signInError.message)
          return { error: signInError.message }
        }
        return { error: null }
      } catch (err: unknown) {
        const message = getAuthErrorMessage(err, 'Sign in failed.')
        setError(message)
        return { error: message }
      }
    },
    [],
  )

  const signInWithGoogle = useCallback(async (): Promise<AuthActionResult> => {
    if (!supabase) {
      const message = supabaseConfigError ?? 'Supabase Auth is not configured.'
      setError(message)
      return { error: message }
    }

    setError(null)
    try {
      const { error: oauthError } = await supabase.auth.signInWithOAuth({
        provider: 'google',
        options: {
          redirectTo: window.location.origin,
        },
      })
      if (oauthError) {
        setError(oauthError.message)
        return { error: oauthError.message }
      }
      return { error: null }
    } catch (err: unknown) {
      const message = getAuthErrorMessage(err, 'Google sign in failed.')
      setError(message)
      return { error: message }
    }
  }, [])

  const signOut = useCallback(async (): Promise<AuthActionResult> => {
    if (!supabase) {
      const message = supabaseConfigError ?? 'Supabase Auth is not configured.'
      setError(message)
      return { error: message }
    }

    setError(null)
    try {
      const { error: signOutError } = await supabase.auth.signOut()
      if (signOutError) {
        setError(signOutError.message)
        return { error: signOutError.message }
      }
      setSession(null)
      setUser(null)
      return { error: null }
    } catch (err: unknown) {
      const message = getAuthErrorMessage(err, 'Sign out failed.')
      setError(message)
      return { error: message }
    }
  }, [])

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      session,
      loading,
      error,
      isConfigured: isSupabaseConfigured,
      signUp,
      signIn,
      signInWithGoogle,
      signOut,
    }),
    [user, session, loading, error, signUp, signIn, signInWithGoogle, signOut],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}
