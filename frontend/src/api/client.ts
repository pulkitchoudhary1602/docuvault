import type { ValidationIssue } from './types'

export const BASE_URL = '/api'
const TOKEN_KEY = 'docuvault.token'

// sessionStorage and not localStorage: it's emptied when the tab is closed.
export const session = {
  getToken: () => sessionStorage.getItem(TOKEN_KEY),
  setToken: (token: string) => sessionStorage.setItem(TOKEN_KEY, token),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
}

let onSessionExpired: () => void = () => {}

/** Set what happens when the server rejects our token. Returns a function to undo it. */
export function setSessionExpiredHandler(handler: () => void): () => void {
  onSessionExpired = handler
  return () => {
    onSessionExpired = () => {}
  }
}

interface ApiErrorOptions {
  status: number
  message: string
  detail?: unknown
  requestId?: string | null
  retryAfter?: number | null
}

export class ApiError extends Error {
  /** The HTTP status, or 0 if there was no response at all. */
  readonly status: number
  readonly detail: unknown
  /** Find this in the server's logs to see what went wrong. */
  readonly requestId: string | null
  /** For 429: how many seconds to wait. */
  readonly retryAfter: number | null

  constructor({ status, message, detail, requestId, retryAfter }: ApiErrorOptions) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.requestId = requestId ?? null
    this.retryAfter = retryAfter ?? null
  }

  get issues(): ValidationIssue[] {
    return Array.isArray(this.detail) ? this.detail.filter(isValidationIssue) : []
  }
}

/** The headers that tell the server who we are. */
export function authHeaders(token: string | null): Record<string, string> {
  return token ? { Authorization: `Bearer ${token}` } : {}
}

interface RequestOptions {
  method?: string
  /** Sent as JSON, except for URLSearchParams (form-encoded) and FormData. */
  body?: unknown
  /** Set to false to not send the token, for example when logging in. */
  auth?: boolean
  signal?: AbortSignal
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  return (await requestWithHeaders<T, never>(path, [], options)).data
}

/** Like request(), but also returns some of the response's headers. */
export async function requestWithHeaders<T, Name extends string>(
  path: string,
  headerNames: Name[],
  options: RequestOptions = {},
): Promise<{ data: T; headers: Record<Name, string | null> }> {
  const token = options.auth === false ? null : session.getToken()
  const headers = new Headers({ Accept: 'application/json', ...authHeaders(token) })

  let body: BodyInit | undefined
  if (options.body instanceof URLSearchParams || options.body instanceof FormData) {
    body = options.body // the browser sets the Content-Type
  } else if (options.body !== undefined) {
    headers.set('Content-Type', 'application/json')
    body = JSON.stringify(options.body)
  }

  let response: Response
  let text: string
  try {
    response = await fetch(BASE_URL + path, {
      method: options.method ?? 'GET',
      headers,
      body,
      signal: options.signal,
    })
    text = await response.text()
  } catch (error) {
    if (options.signal?.aborted) throw error
    throw connectionError()
  }
  const getHeader = (name: string) => response.headers.get(name)
  const data = readResponse<T>({ status: response.status, text, getHeader, token })
  const entries = headerNames.map((name) => [name, getHeader(name)])
  return { data, headers: Object.fromEntries(entries) as Record<Name, string | null> }
}

export function connectionError(): ApiError {
  return new ApiError({
    status: 0,
    message: 'Can’t reach the server. Check your connection and try again.',
  })
}

interface RawResponse {
  status: number
  text: string
  getHeader: (name: string) => string | null
  /** The token that was sent. */
  token: string | null
}

/** Return the data in a response, or throw an ApiError. Also used for uploads. */
export function readResponse<T>({ status, text, getHeader, token }: RawResponse): T {
  const data = parseJson(text)
  const requestId = getHeader('X-Request-ID')
  if (status < 200 || status >= 300) {
    // Compare the tokens, because the user may have logged in again meanwhile.
    if (status === 401 && token && token === session.getToken()) {
      session.clear()
      onSessionExpired()
    }
    const detail = isObject(data) ? data.detail : undefined
    const retryAfter = parseSeconds(getHeader('Retry-After'))
    throw new ApiError({
      status,
      message: errorMessage(status, detail, retryAfter),
      detail,
      requestId,
      retryAfter,
    })
  }
  if (text && data === undefined) {
    throw new ApiError({
      status,
      message: 'The server sent an unexpected answer.',
      requestId,
    })
  }
  return data as T // undefined if there is no content (204)
}

function errorMessage(status: number, detail: unknown, retryAfter: number | null): string {
  if (status === 429) {
    return retryAfter === null
      ? 'Rate limit reached. Wait a moment and try again.'
      : `Rate limit reached. Try again in ${retryAfter} ${retryAfter === 1 ? 'second' : 'seconds'}.`
  }
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail)) {
    const messages = detail.filter(isValidationIssue).map(issueMessage)
    if (messages.length > 0) return messages.join('. ')
  }
  if (status === 413) return 'The file is too large.'
  if (status === 415) return 'This type of file is not supported.'
  if (status >= 500) return 'The server has a problem. Try again in a moment.'
  return `The request failed (status ${status}).`
}

function issueMessage({ loc, msg }: ValidationIssue): string {
  // The first part only says where the field is: ["body", "email"] becomes "email".
  const field = loc.slice(1).join('.')
  return field ? `${field}: ${msg}` : msg
}

function isValidationIssue(value: unknown): value is ValidationIssue {
  return isObject(value) && Array.isArray(value.loc) && typeof value.msg === 'string'
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text)
  } catch {
    return undefined
  }
}

function parseSeconds(header: string | null): number | null {
  return header && /^\d+$/.test(header) ? Number(header) : null
}
