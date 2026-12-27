import type { Session, User } from '@supabase/supabase-js'
import { createContext } from 'react'

export interface AuthActionResult {
  error: string | null
}

export interface SignUpResult extends AuthActionResult {
  user: User | null
  session: Session | null
  needsEmailConfirmation: boolean
}

export interface AuthContextValue {
  user: User | null
  session: Session | null
  loading: boolean
  error: string | null
  isConfigured: boolean
  signUp: (email: string, password: string) => Promise<SignUpResult>
  signIn: (email: string, password: string) => Promise<AuthActionResult>
  signInWithGoogle: () => Promise<AuthActionResult>
  signOut: () => Promise<AuthActionResult>
}

export const AuthContext = createContext<AuthContextValue | null>(null)
