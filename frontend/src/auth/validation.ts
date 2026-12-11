import type { ApiError } from '../api/client'

export interface FieldErrors {
  email?: string
  password?: string
  inviteCode?: string
}

// The server checks more thoroughly. This only catches typing mistakes early.
const EMAIL = /^[^\s@]+@[^\s@.]+(\.[^\s@.]+)+$/

export function validateEmail(email: string, emptyMessage: string): string | undefined {
  if (!email) return emptyMessage
  if (!EMAIL.test(email)) return 'Enter a complete email address, like name@example.com.'
  return undefined
}

export function validateCredentials(email: string, password: string): FieldErrors {
  const errors: FieldErrors = {}
  const emailError = validateEmail(email, 'Enter your email address.')
  if (emailError) errors.email = emailError

  // Counted like the server does. Plain .length would count an emoji as two.
  const length = [...password].length
  if (!password) errors.password = 'Enter your password.'
  else if (length < 8) errors.password = 'The password must have at least 8 characters.'
  else if (length > 128) errors.password = 'The password can have at most 128 characters.'
  return errors
}

/** The parts of a server error that belong to a certain field. */
export function serverFieldErrors(error: ApiError): FieldErrors {
  if (error.status === 409) return { email: error.message }
  if (error.status === 403) return { inviteCode: error.message }
  const errors: FieldErrors = {}
  for (const { loc, msg } of error.issues) {
    const field = loc.at(-1)
    if (field === 'email' || field === 'username') errors.email ??= msg
    if (field === 'password') errors.password ??= msg
  }
  return errors
}
