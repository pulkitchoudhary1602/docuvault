import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import * as documentsApi from '../api/documents'
import { searchDocuments } from '../api/search'
import type { SearchDocument, SearchResponse } from '../api/types'
import { AuthContext, type Auth } from '../auth/useAuth'
import Layout from '../components/Layout'
import { ToastProvider } from '../components/Toast'
import DocumentsPage from './DocumentsPage'
import SearchPage from './SearchPage'

vi.mock('../api/search')
vi.mock('../api/documents')

function makeResult(values: Partial<SearchDocument> = {}): SearchDocument {
  return {
    document_id: values.filename ?? '1',
    filename: 'report.pdf',
    filename_highlighted: values.filename ?? 'report.pdf',
    status: 'ready',
    matched_in: ['content'],
    content_type: 'application/pdf',
    access: 'owner',
    match_count: 1,
    best_score: 1,
    hits: [{ page_number: 1, score: 1, snippet: 'an <mark>apple</mark> a day' }],
    ...values,
  }
}

function answer(values: Partial<SearchResponse> = {}) {
  const results = values.results ?? [makeResult()]
  return {
    data: {
      query: 'apple',
      total: results.length,
      limit: 10,
      offset: 0,
      results,
      ...values,
    },
    headers: { 'X-Cache': 'MISS', 'X-Request-ID': 'req-1' },
  }
}

const auth: Auth = {
  user: { id: '1', email: 'alice@example.com', role: 'user', created_at: '' },
  loading: false,
  startupError: null,
  retry: () => {},
  login: async () => {},
  register: async () => {},
  logout: () => {},
}

function renderApp(url: string) {
  const router = createMemoryRouter(
    [
      {
        element: <Layout />,
        children: [
          { path: '/', element: <DocumentsPage /> },
          { path: '/search', element: <SearchPage /> },
        ],
      },
    ],
    { initialEntries: [url] },
  )
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <AuthContext value={auth}>
          <RouterProvider router={router} />
        </AuthContext>
      </ToastProvider>
    </QueryClientProvider>,
  )
  const currentUrl = () => router.state.location.pathname + router.state.location.search
  return { router, currentUrl }
}

const box = () => screen.getByRole('combobox', { name: 'Search documents' })

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(searchDocuments).mockImplementation(async (query) => answer({ query }))
  vi.mocked(documentsApi.listDocuments).mockResolvedValue({
    items: [],
    total: 0,
    limit: 10,
    offset: 0,
  })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('results', () => {
  it('are grouped by document', async () => {
    vi.mocked(searchDocuments).mockResolvedValue(
      answer({
        results: [
          makeResult({
            match_count: 7,
            hits: [2, 5, 9].map((page_number) => ({
              page_number,
              score: 1,
              snippet: `<mark>apple</mark> ${page_number} &lt;script&gt;`,
            })),
          }),
          makeResult({ filename: 'other.txt', access: 'view' }),
        ],
      }),
    )
    renderApp('/search?q=apple')

    expect(await screen.findByRole('heading', { name: 'report.pdf' })).toBeInTheDocument()
    expect(screen.getByText('7 matching pages')).toBeInTheDocument()
    expect(screen.getByText('1 matching page')).toBeInTheDocument()
    for (const page of ['Page 2', 'Page 5', 'Page 9']) {
      expect(screen.getByText(page)).toBeInTheDocument()
    }
    expect(screen.getAllByText('apple')[0].tagName).toBe('MARK')
    expect(screen.getByText('2 <script>')).toBeInTheDocument()
    expect(screen.getByText('Owner')).toBeInTheDocument()
    expect(screen.getByText('Can view')).toBeInTheDocument()
    expect(screen.getByText('2 documents match “apple”')).toHaveAttribute('aria-live', 'polite')
    expect(screen.getByText('Cache: MISS, request: req-1')).toBeInTheDocument()
  })

  it('can be downloaded', async () => {
    vi.mocked(documentsApi.getDownloadUrl).mockResolvedValue({
      url: 'x',
      expires_in: 1,
    })
    renderApp('/search?q=apple')
    await userEvent.click(await screen.findByRole('button', { name: 'Download report.pdf' }))
    expect(documentsApi.getDownloadUrl).toHaveBeenCalledWith('1')
  })

  it('can be viewed if PDF or text, but not DOCX', async () => {
    vi.mocked(documentsApi.getDownloadUrl).mockResolvedValue({
      url: 'x',
      expires_in: 1,
    })
    const docx = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    vi.mocked(searchDocuments).mockResolvedValue(
      answer({
        results: [
          makeResult(),
          makeResult({ filename: 'notes.txt', content_type: 'text/plain' }),
          makeResult({ filename: 'letter.docx', content_type: docx }),
        ],
      }),
    )
    renderApp('/search?q=apple')
    expect(await screen.findByRole('button', { name: 'View notes.txt' })).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: 'Download letter.docx' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'View letter.docx' })).toBeNull()

    await userEvent.click(screen.getByRole('button', { name: 'View report.pdf' }))
    expect(documentsApi.getDownloadUrl).toHaveBeenCalledWith('1', {
      inline: true,
    })
  })

  it('have an empty state', async () => {
    vi.mocked(searchDocuments).mockResolvedValue(answer({ results: [] }))
    renderApp('/search?q=apple')

    expect(await screen.findByText('No documents match “apple”')).toBeInTheDocument()
    expect(screen.getByText('Search tips').closest('details')).toHaveAttribute('open')
  })

  it('have an error state with retry', async () => {
    vi.mocked(searchDocuments).mockRejectedValueOnce(
      new ApiError({ status: 500, message: 'The server has a problem.' }),
    )
    renderApp('/search?q=apple')

    expect(await screen.findByRole('alert')).toHaveTextContent('The server has a problem.')
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('report.pdf')).toBeInTheDocument()
  })

  it('show a toast when the rate limit is reached', async () => {
    vi.mocked(searchDocuments).mockRejectedValue(
      new ApiError({
        status: 429,
        message: 'Rate limit reached.',
        retryAfter: 12,
      }),
    )
    renderApp('/search?q=apple')
    expect(
      await screen.findByText('That’s a lot of searches. Try again in 12 seconds.'),
    ).toBeInTheDocument()
  })

  it.each(['/search', '/search?q=', '/search?q=%20a%20'])('are not fetched for %s', (url) => {
    renderApp(url)
    expect(screen.getByText(/at least 2 characters/)).toBeInTheDocument()
    expect(searchDocuments).not.toHaveBeenCalled()
  })
})

describe('scope', () => {
  it('is in the URL, except the default', async () => {
    const { currentUrl } = renderApp('/search?q=apple&offset=10')
    await screen.findByText('report.pdf')
    expect(screen.getByRole('radio', { name: 'All' })).toBeChecked()

    await userEvent.click(screen.getByRole('radio', { name: 'Names' }))
    expect(currentUrl()).toBe('/search?q=apple&scope=name')
    const [call] = vi.mocked(searchDocuments).mock.calls.slice(-1)
    expect(call).toEqual(['apple', 10, 0, expect.any(AbortSignal), 'name'])

    await userEvent.click(screen.getByRole('radio', { name: 'Contents' }))
    expect(currentUrl()).toBe('/search?q=apple&scope=content')

    await userEvent.click(screen.getByRole('radio', { name: 'All' }))
    expect(currentUrl()).toBe('/search?q=apple')
  })
})

describe('name matches', () => {
  it.each([
    ['ready', null],
    ['processing', /can’t be searched yet/],
    ['failed', /couldn’t be read/],
  ] as const)('are shown for %s documents', async (status, note) => {
    vi.mocked(searchDocuments).mockResolvedValue(
      answer({
        results: [
          makeResult({
            filename: '<b>apple</b>.txt',
            filename_highlighted: '&lt;b&gt;<mark>apple</mark>&lt;/b&gt;.txt',
            status,
            matched_in: ['name'],
            match_count: 0,
            hits: [],
          }),
        ],
      }),
    )
    renderApp('/search?q=apple')

    expect(await screen.findByRole('heading', { name: '<b>apple</b>.txt' })).toBeInTheDocument()
    expect(screen.getByText('apple').tagName).toBe('MARK')
    expect(screen.getByText('Matched by name')).toBeInTheDocument()
    expect(screen.getByText('Name')).toBeInTheDocument()
    expect(screen.queryByText('Content')).toBeNull()
    expect(screen.queryByText(/matching page/)).toBeNull()
    if (note) expect(screen.getByText(note)).toBeInTheDocument()
    else expect(screen.queryByText(/Its contents/)).toBeNull()
  })
})

describe('pages', () => {
  beforeEach(() => {
    vi.mocked(searchDocuments).mockImplementation(async (query, limit, offset) =>
      answer({
        query,
        limit,
        offset,
        total: 25,
        results: offset < 25 ? [makeResult({ filename: `from-${offset}.txt` })] : [],
      }),
    )
  })

  it('are in the URL', async () => {
    const { currentUrl } = renderApp('/search?q=apple')
    await screen.findByText('from-0.txt')
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('from-10.txt')).toBeInTheDocument()
    expect(currentUrl()).toBe('/search?q=apple&offset=10')

    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('from-20.txt')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: 'Previous' }))
    expect(await screen.findByText('from-10.txt')).toBeInTheDocument()
  })

  it('read limit and offset', async () => {
    renderApp('/search?q=apple&limit=5&offset=15')
    await screen.findByText('from-15.txt')
    expect(searchDocuments).toHaveBeenCalledWith('apple', 5, 15, expect.any(AbortSignal), 'all')
  })

  it.each(['limit=0', 'limit=51', 'limit=x&offset=-1', 'offset=1.5'])('ignore %s', async (rest) => {
    renderApp(`/search?q=apple&${rest}`)
    await screen.findByText('from-0.txt')
    expect(searchDocuments).toHaveBeenCalledWith('apple', 10, 0, expect.any(AbortSignal), 'all')
  })

  it('go to the last one if the offset is too large', async () => {
    const { currentUrl } = renderApp('/search?q=apple&offset=100')
    await screen.findByText('from-20.txt')
    expect(currentUrl()).toBe('/search?q=apple&offset=20')
  })
})

describe('search box', () => {
  const type = (text: string) => fireEvent.change(box(), { target: { value: text } })
  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

  it('updates the search page after a pause in typing, without Enter', async () => {
    vi.useFakeTimers()
    const { router, currentUrl } = renderApp('/search?scope=name')
    type('ap')
    await wait(150)
    type('apple')
    await wait(199)
    expect(currentUrl()).toBe('/search?scope=name')

    await wait(1)

    expect(currentUrl()).toBe('/search?q=apple&scope=name')
    expect(router.state.historyAction).toBe('REPLACE')
    expect(searchDocuments).toHaveBeenCalledOnce()
    expect(screen.queryByRole('listbox')).toBeNull() // the page shows the results
  })

  it('needs 2 characters', async () => {
    vi.useFakeTimers()
    const { currentUrl } = renderApp('/search')
    type(' a ')
    await wait(1000)
    expect(currentUrl()).toBe('/search')
  })

  it('searches at once on Enter, and only once', async () => {
    vi.useFakeTimers()
    const { currentUrl } = renderApp('/')
    type('apple')
    fireEvent.submit(screen.getByRole('search'))
    await wait(0)
    expect(currentUrl()).toBe('/search?q=apple')
    await wait(1000)
    expect(searchDocuments).toHaveBeenCalledOnce()
  })

  it('does not search after going to another page', async () => {
    vi.useFakeTimers()
    const { currentUrl } = renderApp('/search?q=apple')
    type('pear')
    fireEvent.click(screen.getByRole('link', { name: 'DocuVault' }))
    await wait(1000)
    expect(currentUrl()).toBe('/')
  })

  it('keeps old results until the new ones are here, and cancels the old request', async () => {
    renderApp('/search?q=apple')
    await screen.findByText('report.pdf')
    const signals: (AbortSignal | undefined)[] = []
    vi.mocked(searchDocuments).mockImplementation((_q, _limit, _offset, signal) => {
      signals.push(signal)
      return new Promise(() => {})
    })

    type('pear')
    await waitFor(() => expect(signals).toHaveLength(1))
    expect(screen.getByText('report.pdf')).toBeInTheDocument()
    type('plum')
    await waitFor(() => expect(signals).toHaveLength(2))

    expect(signals[0]?.aborted).toBe(true)
    expect(signals[1]?.aborted).toBe(false)
  })

  it('follows the URL', async () => {
    const { router, currentUrl } = renderApp('/')
    expect(box()).toHaveValue('')
    type('apple')
    fireEvent.submit(screen.getByRole('search'))
    await screen.findByText('report.pdf')
    type('pear tree ') // replaces "apple" in the history
    await waitFor(() => expect(currentUrl()).toBe('/search?q=pear+tree'))
    expect(box()).toHaveValue('pear tree ') // doesn't lose the space

    await act(() => router.navigate(-1))
    expect(currentUrl()).toBe('/')
    expect(box()).toHaveValue('')

    await act(() => router.navigate(1))
    expect(box()).toHaveValue('pear tree')
  })

  it('a new search starts at the first page', async () => {
    const { currentUrl } = renderApp('/search?q=apple&offset=0&limit=5')
    expect(box()).toHaveValue('apple')
    type('pear')
    await waitFor(() => expect(currentUrl()).toBe('/search?q=pear'))
  })
})

it('searching does not cancel uploads', async () => {
  let signal: AbortSignal | undefined
  vi.mocked(documentsApi.uploadDocument).mockImplementation((_file, options) => {
    signal = options?.signal
    return new Promise(() => {})
  })
  renderApp('/')
  await userEvent.upload(screen.getByLabelText(/Drop files/), [new File(['x'], 'a.txt')])
  await userEvent.type(box(), 'apple{Enter}')
  await screen.findByText('report.pdf')

  expect(signal?.aborted).toBe(false)
  await userEvent.click(screen.getByRole('link', { name: 'DocuVault' }))
  expect(await screen.findByText('a.txt')).toBeInTheDocument()
})
