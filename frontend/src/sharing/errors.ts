import { ApiError } from '../api/client'
import { errorText } from '../lib/errors'

// The server answers 404 for a missing user and a missing document. Only the text differs.
const UNKNOWN_USER = 'No user with that email'

/** Whether the email address is the problem. */
export function isEmailError(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false
  const { status, detail } = error
  return status === 400 || status === 422 || (status === 404 && detail === UNKNOWN_USER)
}

export function shareErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return errorText(error)
  switch (error.status) {
    case 0: // no connection
    case 401:
    case 429:
      return error.message
    case 400:
      return 'You already own this document. Enter someone else’s email address.'
    case 403:
      return 'Only the owner can change who has access.'
    case 404:
      return error.detail === UNKNOWN_USER
        ? 'No DocuVault account uses this email address.'
        : 'This document no longer exists.'
    case 409:
      return 'The link was turned off in the meantime.'
    case 422:
      return 'This email address isn’t valid.'
    default:
      return 'The server has a problem. Try again in a moment.'
  }
}
