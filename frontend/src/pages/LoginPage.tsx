import { type FormEvent, useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { GoogleIcon } from '../components/GoogleIcon'
import { useAuth } from '../hooks/useAuth'
import '../App.css'
import './AuthPages.css'

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

export function LoginPage() {
  const navigate = useNavigate()
  const { user, loading, isConfigured, signIn, signInWithGoogle } = useAuth()

  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [googleLoading, setGoogleLoading] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)

  if (!loading && user) {
    return <Navigate to="/" replace />
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (submitting || googleLoading) {
      return
    }

    const trimmedEmail = email.trim()
    if (!trimmedEmail || !EMAIL_RE.test(trimmedEmail)) {
      setFormError('Please enter a valid email address.')
      return
    }
    if (!password) {
      setFormError('Please enter your password.')
      return
    }

    setFormError(null)
    setSubmitting(true)
    const { error } = await signIn(trimmedEmail, password)
    setSubmitting(false)

    if (error) {
      setFormError(error)
      return
    }

    navigate('/', { replace: true })
  }

  const handleGoogleSignIn = async () => {
    if (submitting || googleLoading) {
      return
    }
    setFormError(null)
    setGoogleLoading(true)
    const { error } = await signInWithGoogle()
    if (error) {
      setFormError(error)
      setGoogleLoading(false)
    }
  }

  const isBusy = submitting || googleLoading

  return (
    <div className="auth-page">
      <main className="auth-card">
        <div className="auth-brand">
          <Link to="/" className="auth-brand-link">
            <h1>InkWhisper</h1>
          </Link>
          <p className="auth-subtitle">Log in to your reading companion</p>
        </div>

        {!isConfigured && (
          <div className="auth-notice auth-notice-error" role="alert">
            Supabase Auth is not configured yet. Set{' '}
            <code>VITE_SUPABASE_URL</code> and{' '}
            <code>VITE_SUPABASE_PUBLISHABLE_KEY</code> in{' '}
            <code>frontend/.env</code>.
          </div>
        )}

        {formError && (
          <div className="auth-notice auth-notice-error" role="alert">
            {formError}
          </div>
        )}

        <form className="auth-form" onSubmit={(e) => void handleSubmit(e)} noValidate>
          <div className="auth-field">
            <label htmlFor="login-email">Email</label>
            <input
              id="login-email"
              className="auth-input"
              type="email"
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="you@example.com"
              disabled={isBusy}
              required
            />
          </div>

          <div className="auth-field">
            <label htmlFor="login-password">Password</label>
            <div className="auth-password-wrapper">
              <input
                id="login-password"
                className="auth-input"
                type={showPassword ? 'text' : 'password'}
                autoComplete="current-password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                placeholder="Enter your password"
                disabled={isBusy}
                required
              />
              <button
                type="button"
                className="auth-password-toggle"
                onClick={() => setShowPassword((prev) => !prev)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                aria-pressed={showPassword}
                disabled={isBusy}
              >
                {showPassword ? 'Hide' : 'Show'}
              </button>
            </div>
          </div>

          <button
            type="submit"
            className="primary-button auth-submit"
            disabled={isBusy}
          >
            {submitting ? 'Logging in…' : 'Log in'}
          </button>
        </form>

        <div className="auth-divider" aria-hidden="true">
          or
        </div>

        <button
          type="button"
          className="secondary-button auth-google-btn"
          onClick={() => void handleGoogleSignIn()}
          disabled={isBusy}
        >
          <GoogleIcon />
          <span>
            {googleLoading ? 'Redirecting…' : 'Continue with Google'}
          </span>
        </button>

        <p className="auth-footer">
          New to InkWhisper? <Link to="/signup">Create an account</Link>
        </p>
      </main>

      <p className="auth-back-home">
        <Link to="/">← Back to library</Link>
      </p>
    </div>
  )
}
