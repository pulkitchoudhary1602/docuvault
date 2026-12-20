import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App'
import { ApiError, session } from '../api/client'
import * as api from '../api/links'
import PublicLinkPage from './PublicLinkPage'

vi.mock('../api/links', { spy: true })

const TOKEN = 'abc.def'
const DETAILS = {
  filename: '<b>plan</b>.pdf',
  content_type: 'application/pdf',
  size_bytes: 2048,
  created_at: '2026-01-31T12:00:00Z',
}

describe('page', () => {
  function renderPage() {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[`/s/${TOKEN}`]}>
          <Routes>
            <Route path="/s/:token" element={<PublicLinkPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  const error = (status: number) => new ApiError({ status, message: `E${status}` })
  const downloadButton = () => screen.findByRole('button', { name: 'Download' })

  beforeEach(() => {
    vi.mocked(api.getPublicDocument).mockReset().mockResolvedValue(DETAILS)
    vi.mocked(api.getPublicDownloadUrl).mockReset()
  })

  it('shows the details', async () => {
    renderPage()
    expect(screen.getByRole('status')).toHaveTextContent('Loading…')

    expect(await screen.findByRole('heading', { name: DETAILS.filename })).toBeInTheDocument()
    for (const text of ['DocuVault', 'PDF', '2 KB', /January 31, 2026/]) {
      expect(screen.getByText(text)).toBeInTheDocument()
    }
    expect(api.getPublicDocument).toHaveBeenCalledWith(TOKEN, expect.anything())
    expect(document.querySelector('meta[name=referrer]')).toHaveAttribute('content', 'no-referrer')
    expect(screen.queryByRole('search')).toBeNull()
    expect(sessionStorage).toHaveLength(0)
    expect(localStorage).toHaveLength(0)
  })

  it('downloads', async () => {
    vi.mocked(api.getPublicDownloadUrl).mockResolvedValue({
      url: 'http://files.test/x',
      expires_in: 300,
    })
    const links: HTMLAnchorElement[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      links.push(this)
    })
    renderPage()
    await userEvent.click(await downloadButton())

    await waitFor(() => expect(links).toHaveLength(1))
    expect(api.getPublicDownloadUrl).toHaveBeenCalledWith(TOKEN)
    expect(links[0]).toMatchObject({
      href: 'http://files.test/x',
      target: '_blank',
      rel: 'noopener noreferrer',
    })
  })

  it('views a PDF in the browser', async () => {
    vi.mocked(api.getPublicDownloadUrl).mockResolvedValue({
      url: 'http://files.test/x',
      expires_in: 300,
    })
    const links: HTMLAnchorElement[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      links.push(this)
    })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'View' }))

    await waitFor(() => expect(links).toHaveLength(1))
    expect(api.getPublicDownloadUrl).toHaveBeenCalledWith(TOKEN, {
      inline: true,
    })
    expect(links[0]).toMatchObject({
      href: 'http://files.test/x',
      rel: 'noopener noreferrer',
    })
  })

  it.each([
    ['notes.txt', 'text/plain', true],
    [
      'letter.docx',
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
      false,
    ],
  ])('offers view for %s: %s', async (filename, content_type, offered) => {
    vi.mocked(api.getPublicDocument).mockResolvedValue({
      ...DETAILS,
      filename,
      content_type,
    })
    renderPage()
    expect(await downloadButton()).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'View' }) !== null).toBe(offered)
  })

  it.each([
    [415, 'Couldn’t open the document. Try again.'],
    [429, 'Too many requests, try again in a moment.'],
    [404, 'This link is not available'],
  ])('explains why viewing fails (%d)', async (status, message) => {
    vi.mocked(api.getPublicDownloadUrl).mockRejectedValue(error(status))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'View' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
  })

  it('has one message for all links that do not work', async () => {
    vi.mocked(api.getPublicDocument).mockRejectedValue(error(404))
    renderPage()
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /^This link is not available.*It may have been turned off or replaced\./,
    )
    expect(screen.queryByRole('button')).toBeNull()
  })

  it.each([
    [429, 'Too many requests, try again in a moment.'],
    [500, 'Something went wrong.'],
    [401, 'Something went wrong.'],
  ])('can be retried after an error (%d)', async (status, message) => {
    vi.mocked(api.getPublicDocument).mockRejectedValueOnce(error(status))
    renderPage()
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(message)
    expect(alert).not.toHaveTextContent(String(status))

    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await downloadButton()).toBeInTheDocument()
  })

  it.each([
    [404, 'This link is not available'],
    [429, 'Too many requests, try again in a moment.'],
    [500, 'Couldn’t start the download. Try again.'],
  ])('explains why a download fails (%d)', async (status, message) => {
    vi.mocked(api.getPublicDownloadUrl).mockRejectedValue(error(status))
    renderPage()
    await userEvent.click(await downloadButton())
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
  })
})

describe('in the app', () => {
  const USER = {
    id: '1',
    email: 'me@example.com',
    role: 'user',
    created_at: '2026-01-01',
  }
  // A different one for each test, because the app keeps its cache.
  let token = ''
  let tokenCount = 0
  const fetchMock = vi.fn<typeof fetch>()

  /** Opens the link. The public endpoints answer with this status. */
  function open(status: number, body: unknown) {
    token = `abc.${++tokenCount}`
    vi.mocked(api.getPublicDocument).mockRestore()
    vi.mocked(api.getPublicDownloadUrl).mockRestore()
    fetchMock
      .mockReset()
      .mockImplementation(async (input) =>
        String(input).startsWith('/api/public/')
          ? new Response(JSON.stringify(body), { status })
          : new Response(JSON.stringify(USER)),
      )
    vi.stubGlobal('fetch', fetchMock)
    window.history.pushState(null, '', `/s/${token}`)
    render(<App />)
  }

  function expectNoAuthorization() {
    const calls = fetchMock.mock.calls.filter(([url]) => String(url).startsWith('/api/public/'))
    expect(calls.length).toBeGreaterThan(0)
    for (const [, init] of calls) {
      expect(new Headers(init?.headers).has('Authorization')).toBe(false)
    }
  }

  afterEach(() => window.history.pushState(null, '', '/'))

  it('needs no login', async () => {
    open(200, DETAILS)
    expect(await screen.findByText(DETAILS.filename)).toBeInTheDocument()
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([`/api/public/links/${token}`])
    expectNoAuthorization()
  })

  it('is the same when logged in', async () => {
    session.setToken('my-token')
    open(200, DETAILS)
    await userEvent.click(await screen.findByRole('button', { name: 'Download' }))
    await screen.findByRole('alert') // the fake answer has no download URL
    expect(screen.queryByText(USER.email)).toBeNull()
    expect(fetchMock.mock.calls.map(([url]) => url)).toContain(
      `/api/public/links/${token}/download`,
    )
    expectNoAuthorization()
  })

  it.each([401, 404])('does not log out or go to the login page (%d)', async (status) => {
    session.setToken('my-token')
    open(status, { detail: 'x' })
    await screen.findByRole('alert')
    expect(window.location.pathname).toBe(`/s/${token}`)
    expect(session.getToken()).toBe('my-token')
    expectNoAuthorization()
  })
})
