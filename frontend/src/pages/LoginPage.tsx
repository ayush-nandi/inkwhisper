import { type FormEvent, useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { BrandMark } from '../components/BrandMark'
import { GoogleIcon } from '../components/GoogleIcon'
import { IconArrowLeft } from '../components/Icons'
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
    <div className="auth-shell">
      <aside className="auth-editorial" aria-label="About InkWhisper">
        <Link to="/" className="brand-lockup">
          <BrandMark size={26} />
          <span>InkWhisper</span>
        </Link>

        <div className="auth-editorial-center">
          <h2 className="auth-editorial-title">
            A quiet room for every book you own.
          </h2>
          <p className="auth-editorial-copy">
            Pick up on the exact page you left off, generate spoiler-aware
            recaps, and revisit chapters without losing your place.
          </p>
        </div>

        <div>
          <div className="auth-spine-row" aria-hidden="true">
            <span className="auth-spine auth-spine--1" />
            <span className="auth-spine auth-spine--2" />
            <span className="auth-spine auth-spine--3" />
            <span className="auth-spine auth-spine--4" />
            <span className="auth-spine auth-spine--5" />
          </div>
          <p className="auth-editorial-meta">PERSONAL EPUB COMPANION</p>
        </div>
      </aside>

      <main className="auth-main">
        <div className="auth-mobile-brand">
          <Link to="/" className="brand-lockup">
            <BrandMark size={24} />
            <span>InkWhisper</span>
          </Link>
        </div>

        <div className="auth-panel">
          <div className="auth-header">
            <h1>Welcome back</h1>
            <p className="auth-subtitle">Log in to return to your shelf.</p>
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

          <form
            className="auth-form"
            onSubmit={(e) => void handleSubmit(e)}
            noValidate
          >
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
              className="btn btn--primary btn--lg auth-submit"
              disabled={isBusy}
            >
              {submitting && <span className="spinner" aria-hidden="true" />}
              <span>{submitting ? 'Logging in…' : 'Log in'}</span>
            </button>
          </form>

          <div className="auth-divider" aria-hidden="true">
            or
          </div>

          <button
            type="button"
            className="btn btn--outline btn--lg auth-google-btn"
            onClick={() => void handleGoogleSignIn()}
            disabled={isBusy}
          >
            {googleLoading ? (
              <span className="spinner" aria-hidden="true" />
            ) : (
              <GoogleIcon />
            )}
            <span>
              {googleLoading ? 'Redirecting…' : 'Continue with Google'}
            </span>
          </button>

          <p className="auth-footer">
            New to InkWhisper? <Link to="/signup">Create an account</Link>
          </p>
        </div>

        <p className="auth-back-home">
          <Link to="/">
            <IconArrowLeft size={14} />
            <span>Back to home</span>
          </Link>
        </p>
      </main>
    </div>
  )
}
