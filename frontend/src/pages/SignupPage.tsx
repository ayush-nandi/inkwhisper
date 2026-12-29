import { type FormEvent, useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { BrandMark } from '../components/BrandMark'
import { GoogleIcon } from '../components/GoogleIcon'
import { IconArrowLeft } from '../components/Icons'
import { useAuth } from '../hooks/useAuth'
import '../App.css'
import './AuthPages.css'

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
const MIN_PASSWORD_LENGTH = 6

export function SignupPage() {
  const navigate = useNavigate()
  const { user, loading, isConfigured, signUp, signInWithGoogle } = useAuth()

  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [googleLoading, setGoogleLoading] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [confirmationEmail, setConfirmationEmail] = useState<string | null>(
    null,
  )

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
    if (!password || password.length < MIN_PASSWORD_LENGTH) {
      setFormError(
        `Password must be at least ${MIN_PASSWORD_LENGTH} characters long.`,
      )
      return
    }
    if (password !== confirmPassword) {
      setFormError('Passwords do not match.')
      return
    }

    setFormError(null)
    setConfirmationEmail(null)
    setSubmitting(true)
    const result = await signUp(trimmedEmail, password)
    setSubmitting(false)

    if (result.error) {
      setFormError(result.error)
      return
    }

    if (result.needsEmailConfirmation) {
      setConfirmationEmail(trimmedEmail)
      setPassword('')
      setConfirmPassword('')
      return
    }

    navigate('/', { replace: true })
  }

  const handleGoogleSignIn = async () => {
    if (submitting || googleLoading) {
      return
    }
    setFormError(null)
    setConfirmationEmail(null)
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
            Start a shelf that remembers every page.
          </h2>
          <p className="auth-editorial-copy">
            Upload your EPUBs to a private library with automatic progress
            saving, spoiler-safe recaps, and voice summaries.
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
            <h1>Create your account</h1>
            <p className="auth-subtitle">
              Set up your private EPUB and PDF reading library.
            </p>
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

          {confirmationEmail && (
            <div className="auth-notice auth-notice-success" role="status">
              Account created. Check <strong>{confirmationEmail}</strong> to
              confirm your email address before logging in.
            </div>
          )}

          <form
            className="auth-form"
            onSubmit={(e) => void handleSubmit(e)}
            noValidate
          >
            <div className="auth-field">
              <label htmlFor="signup-email">Email</label>
              <input
                id="signup-email"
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
              <label htmlFor="signup-password">Password</label>
              <div className="auth-password-wrapper">
                <input
                  id="signup-password"
                  className="auth-input"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete="new-password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  placeholder="At least 6 characters"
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

            <div className="auth-field">
              <label htmlFor="signup-confirm-password">Confirm password</label>
              <input
                id="signup-confirm-password"
                className="auth-input"
                type={showPassword ? 'text' : 'password'}
                autoComplete="new-password"
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
                placeholder="Re-enter your password"
                disabled={isBusy}
                required
              />
            </div>

            <button
              type="submit"
              className="btn btn--primary btn--lg auth-submit"
              disabled={isBusy}
            >
              {submitting && <span className="spinner" aria-hidden="true" />}
              <span>{submitting ? 'Creating account…' : 'Sign up'}</span>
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
            Already have an account? <Link to="/login">Log in</Link>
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
