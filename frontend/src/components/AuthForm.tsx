import { useRef, useState, type FormEvent } from 'react'
import { Navigate, NavLink, useLocation, type Location } from 'react-router-dom'
import { ApiError } from '../api/client'
import { useAuth } from '../auth/useAuth'
import { serverFieldErrors, validateCredentials, type FieldErrors } from '../auth/validation'
import LoadingScreen from './LoadingScreen'
import TextField from './TextField'

/** What the router remembers when it sends someone to /login or /register. */
export interface AuthLocationState {
  from?: Location
  email?: string
  notice?: string
}

interface Props {
  title: string
  submitLabel: string
  submittingLabel: string
  passwordHint?: string
  passwordAutoComplete: 'current-password' | 'new-password'
  askForInviteCode?: boolean
  onSubmit: (email: string, password: string, inviteCode?: string) => Promise<void>
}

/** The page for logging in or registering: a folder with a tab for each. */
export default function AuthForm(props: Props) {
  const { user, loading } = useAuth()
  const location = useLocation()
  const state = location.state as AuthLocationState | null

  const emailRef = useRef<HTMLInputElement>(null)
  const passwordRef = useRef<HTMLInputElement>(null)
  const inviteCodeRef = useRef<HTMLInputElement>(null)
  const [email, setEmail] = useState(state?.email ?? '')
  const [password, setPassword] = useState('')
  const [inviteCode, setInviteCode] = useState('')
  // The server asked for it, although we didn't know that it's needed.
  const [inviteCodeDemanded, setInviteCodeDemanded] = useState(false)
  const askForInviteCode = props.askForInviteCode || inviteCodeDemanded
  const [errors, setErrors] = useState<FieldErrors>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  if (loading) return <LoadingScreen />
  // This is also what leaves the page after logging in.
  if (user) return <Navigate to={state?.from ?? '/'} replace />

  function showErrors(fieldErrors: FieldErrors) {
    setErrors(fieldErrors)
    if (fieldErrors.email) emailRef.current?.focus()
    else if (fieldErrors.password) passwordRef.current?.focus()
    else if (fieldErrors.inviteCode) inviteCodeRef.current?.focus()
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (submitting) return
    const trimmedEmail = email.trim()
    const problems = validateCredentials(trimmedEmail, password)
    const code = askForInviteCode ? inviteCode.trim() : undefined
    if (code === '') problems.inviteCode = 'Enter your invite code.'
    setFormError(null)
    showErrors(problems)
    if (problems.email || problems.password || problems.inviteCode) return

    setSubmitting(true)
    try {
      await props.onSubmit(trimmedEmail, password, code)
    } catch (error) {
      const fieldErrors = error instanceof ApiError ? serverFieldErrors(error) : {}
      if (fieldErrors.inviteCode) setInviteCodeDemanded(true)
      showErrors(fieldErrors)
      if (!fieldErrors.email && !fieldErrors.password && !fieldErrors.inviteCode) {
        setFormError(error instanceof Error ? error.message : 'Something went wrong.')
        // Wrong email or password: most likely the password.
        if (error instanceof ApiError && error.status === 401) passwordRef.current?.select()
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="flex min-h-dvh flex-col items-center px-4 py-10 sm:justify-center">
      <div className="w-full max-w-md">
        <p className="mb-8 text-center text-3xl font-bold tracking-tight">DocuVault</p>

        <nav aria-label="Account" className="flex gap-1 pl-4">
          <FolderTab to="/login" label="Log in" state={state} />
          <FolderTab to="/register" label="Create account" state={state} />
        </nav>

        <div className="rounded-lg border border-edge bg-white p-6 sm:p-8">
          <h1 className="mb-6 text-xl font-bold">{props.title}</h1>

          {state?.notice && !formError && (
            <p role="status" className="mb-5 rounded bg-desk px-3 py-2.5">
              {state.notice}
            </p>
          )}
          {formError && (
            <p role="alert" className="mb-5 rounded bg-danger-soft px-3 py-2.5 text-danger">
              {formError}
            </p>
          )}

          <form onSubmit={handleSubmit} noValidate aria-busy={submitting} className="space-y-5">
            <TextField
              ref={emailRef}
              label="Email"
              type="email"
              name="email"
              autoComplete="username"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              error={errors.email}
            />
            <TextField
              ref={passwordRef}
              label="Password"
              type="password"
              name="password"
              autoComplete={props.passwordAutoComplete}
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              hint={props.passwordHint}
              error={errors.password}
            />
            {askForInviteCode && (
              <TextField
                ref={inviteCodeRef}
                label="Invite code"
                name="invite-code"
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
                maxLength={256}
                required
                value={inviteCode}
                onChange={(event) => setInviteCode(event.target.value)}
                hint="You need a code to create an account here."
                error={errors.inviteCode}
              />
            )}
            <button type="submit" disabled={submitting} className="button-primary w-full">
              {submitting ? props.submittingLabel : props.submitLabel}
            </button>
            {/* Tells screen readers about errors that are shown next to the fields. */}
            <p role="alert" className="sr-only">
              {[errors.email, errors.password, errors.inviteCode].filter(Boolean).join(' ')}
            </p>
          </form>
        </div>
      </div>
    </main>
  )
}

interface FolderTabProps {
  to: string
  label: string
  state: AuthLocationState | null
}

function FolderTab({ to, label, state }: FolderTabProps) {
  return (
    <NavLink
      to={to}
      state={{ from: state?.from }}
      // -mb-px: the open tab covers the folder's edge, so they look like one piece.
      className={({ isActive }) =>
        `relative -mb-px rounded-t-lg border border-edge px-4 py-2 font-semibold ${
          isActive ? 'border-b-white bg-white' : 'bg-tab text-muted hover:text-ink'
        }`
      }
    >
      {label}
    </NavLink>
  )
}
