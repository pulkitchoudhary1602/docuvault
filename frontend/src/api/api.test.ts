import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, readResponse, request, session, setSessionExpiredHandler } from './client'
import { uploadDocument } from './documents'
import { searchDocuments } from './search'

function read(status: number, body: unknown, headers: Record<string, string> = {}) {
  return readResponse({
    status,
    text: typeof body === 'string' ? body : JSON.stringify(body),
    getHeader: (name) => headers[name] ?? null,
    token: null,
  })
}

function errorOf(...args: Parameters<typeof read>): ApiError {
  try {
    read(...args)
  } catch (error) {
    if (error instanceof ApiError) return error
  }
  throw new Error('expected an ApiError')
}

describe('ApiError', () => {
  it('uses a detail that is a string', () => {
    const error = errorOf(409, { detail: 'Email already registered' }, { 'X-Request-ID': 'abc' })
    expect(error).toMatchObject({
      status: 409,
      message: 'Email already registered',
      detail: 'Email already registered',
      requestId: 'abc',
    })
  })

  it('joins the messages of validation errors', () => {
    const error = errorOf(422, {
      detail: [
        { loc: ['body', 'email'], msg: 'not an email', type: 'x' },
        { loc: ['body'], msg: 'bad input', type: 'x' },
      ],
    })
    expect(error.message).toBe('email: not an email. bad input')
    expect(error.issues).toHaveLength(2)
  })

  it('says how long to wait', () => {
    const error = errorOf(429, { detail: 'Too many requests' }, { 'Retry-After': '12' })
    expect(error.message).toBe('Rate limit reached. Try again in 12 seconds.')
    expect(error.retryAfter).toBe(12)
  })

  it.each([
    [500, '<html>', /server has a problem/],
    [413, '<html>', /too large/],
    [422, { detail: [1, null] }, /status 422/],
  ])('has a fallback for status %d', (status, body, message) => {
    expect(errorOf(status, body).message).toMatch(message)
  })
})

it('logs out on a 401, but only if the token is still the current one', async () => {
  const expired = vi.fn()
  const undo = setSessionExpiredHandler(expired)
  session.setToken('old')
  vi.stubGlobal('fetch', async () => {
    session.setToken('new') // logged in again while the request was running
    return new Response('{}', { status: 401 })
  })
  await expect(request('/x')).rejects.toThrow()
  expect(expired).not.toHaveBeenCalled()

  await expect(request('/x')).rejects.toThrow()
  expect(expired).toHaveBeenCalledOnce()
  expect(session.getToken()).toBeNull()
  undo()
})

class FakeXhr {
  static last: FakeXhr
  static reply = { status: 201, body: '{"id":"1"}', headers: {} as Record<string, string> }
  headers: Record<string, string> = {}
  upload: { onprogress?: (event: object) => void } = {}
  status = 0
  responseText = ''
  url = ''
  onload?: () => void
  onerror?: () => void
  onabort?: () => void
  onloadend?: () => void

  constructor() {
    FakeXhr.last = this
  }
  open(method: string, url: string) {
    this.url = `${method} ${url}`
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value
  }
  getResponseHeader(name: string) {
    return FakeXhr.reply.headers[name] ?? null
  }
  send() {
    this.upload.onprogress?.({ lengthComputable: true, loaded: 1, total: 4 })
    this.status = FakeXhr.reply.status
    this.responseText = FakeXhr.reply.body
    if (this.status === 0) this.onerror?.()
    else if (this.status > 0) this.onload?.()
    this.onloadend?.()
  }
  abort() {
    this.onabort?.()
  }
}

describe('uploadDocument', () => {
  const file = new File(['x'], 'a.txt')

  beforeEach(() => {
    vi.stubGlobal('XMLHttpRequest', FakeXhr)
  })

  it('sends the token and reports progress', async () => {
    session.setToken('secret')
    FakeXhr.reply = { status: 201, body: '{"id":"1"}', headers: {} }
    const onProgress = vi.fn()

    await expect(uploadDocument(file, { onProgress })).resolves.toEqual({ id: '1' })

    expect(FakeXhr.last.url).toBe('POST /api/documents')
    expect(FakeXhr.last.headers.Authorization).toBe('Bearer secret')
    expect(onProgress).toHaveBeenCalledWith(0.25)
  })

  it.each([
    [400, { detail: 'File is empty' }, {}, 'File is empty'],
    [413, { detail: 'File is larger than 20 MB' }, {}, 'File is larger than 20 MB'],
    [415, { detail: 'Only .pdf' }, {}, 'Only .pdf'],
    [429, {}, { 'Retry-After': '1' }, 'Rate limit reached. Try again in 1 second.'],
    [0, '', {}, /reach the server/],
  ])('turns status %d into an ApiError', async (status, body, headers, message) => {
    FakeXhr.reply = { status, body: JSON.stringify(body), headers }
    const error: unknown = await uploadDocument(file).catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status, message: expect.stringMatching(message) })
  })

  it('can be cancelled', async () => {
    vi.spyOn(FakeXhr.prototype, 'send').mockImplementation(() => {})
    const controller = new AbortController()
    const upload = uploadDocument(file, { signal: controller.signal })
    controller.abort()
    await expect(upload).rejects.toMatchObject({ name: 'AbortError' })
  })
})

it('searchDocuments returns headers too', async () => {
  const fetch = vi.fn(
    async (_url: string) => new Response('{"total":0}', { headers: { 'X-Cache': 'HIT' } }),
  )
  vi.stubGlobal('fetch', fetch)

  expect(await searchDocuments('a & "b"', 10, 20)).toEqual({
    data: { total: 0 },
    headers: { 'X-Cache': 'HIT', 'X-Request-ID': null },
  })
  expect(fetch.mock.calls[0][0]).toBe('/api/search?q=a+%26+%22b%22&limit=10&offset=20')

  await searchDocuments('ab', 10, 0, undefined, 'name').catch(() => {})
  expect(fetch.mock.calls[1][0]).toBe('/api/search?q=ab&limit=10&offset=0&scope=name')
})
