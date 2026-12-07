import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { searchDocuments } from '../api/search'
import type { SearchDocument } from '../api/types'
import SearchBox from './SearchBox'

vi.mock('../api/search')

function makeResult(filename: string, values: Partial<SearchDocument> = {}): SearchDocument {
  return {
    document_id: filename,
    filename,
    filename_highlighted: filename,
    content_type: 'text/plain',
    access: 'owner',
    status: 'ready',
    matched_in: ['name'],
    match_count: 0,
    best_score: 0,
    hits: [],
    ...values,
  }
}

function answer(query: string, results: SearchDocument[]) {
  return {
    data: { query, total: results.length, limit: 6, offset: 0, results },
    headers: { 'X-Cache': null, 'X-Request-ID': null },
  }
}

function renderBox() {
  const page = (
    <>
      <SearchBox />
      <button type="button">Elsewhere</button>
    </>
  )
  const router = createMemoryRouter([
    { path: '/', element: page },
    { path: '/search', element: page },
  ])
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return () => router.state.location.pathname + router.state.location.search
}

const box = () => screen.getByRole('combobox', { name: 'Search documents' })
const options = () => screen.getAllByRole('option')
const type = (text: string) => fireEvent.change(box(), { target: { value: text } })
const press = (key: string) => fireEvent.keyDown(box(), { key })
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))

async function search(text: string) {
  type(text)
  await wait(200)
  await wait(10) // React has sent the request by now
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
  vi.mocked(searchDocuments).mockImplementation(async (q) =>
    answer(q, [makeResult('one.txt'), makeResult('two.txt')]),
  )
})

afterEach(() => {
  vi.useRealTimers()
})

describe('requests', () => {
  it('wait for a pause in typing', async () => {
    const currentUrl = renderBox()
    type('ap')
    await wait(150)
    type(' apple ')
    await wait(199)
    expect(searchDocuments).not.toHaveBeenCalled()
    expect(screen.getByText('Searching…')).toBeInTheDocument()

    await wait(1)
    await wait(10)

    expect(searchDocuments).toHaveBeenCalledOnce()
    expect(vi.mocked(searchDocuments).mock.calls[0].slice(0, 3)).toEqual(['apple', 6, 0])
    expect(options().map((o) => o.textContent)).toEqual([
      'one.txtReadyName',
      'two.txtReadyName',
      'See all results for “apple”',
    ])
    expect(box()).toHaveAttribute('aria-expanded', 'true')
    expect(box()).toHaveAttribute('aria-controls', screen.getByRole('listbox').id)
    expect(screen.getByText('2 documents match “apple”')).toHaveAttribute('aria-live', 'polite')
    expect(currentUrl()).toBe('/')
  })

  it('are not sent for empty text', async () => {
    renderBox()
    await search('   ')
    type('apple')
    await search('')

    expect(searchDocuments).not.toHaveBeenCalled()
    expect(box()).toHaveAttribute('aria-expanded', 'false')
  })

  it('are not sent for one character, which the server rejects', async () => {
    renderBox()
    await search('a')

    expect(searchDocuments).not.toHaveBeenCalled()
    expect(screen.getByText('Type at least 2 characters')).toBeInTheDocument()
  })

  it('only the latest one counts, whatever order the answers come in', async () => {
    const finish: Record<string, () => void> = {}
    vi.mocked(searchDocuments).mockImplementation(
      (q) =>
        new Promise((resolve) => {
          finish[q] = () => resolve(answer(q, [makeResult(`${q}.txt`)]))
        }),
    )
    renderBox()
    await search('first')
    await search('second')

    finish.second()
    await wait(10)
    expect(screen.getByText('second.txt')).toBeInTheDocument()
    finish.first()
    await wait(10)

    expect(screen.getByText('second.txt')).toBeInTheDocument()
    expect(screen.queryByText('first.txt')).toBeNull()
  })

  it('keep the old results until they are done', async () => {
    renderBox()
    await search('apple')
    vi.mocked(searchDocuments).mockReturnValue(new Promise(() => {}))

    await search('apples')

    expect(screen.getByText('one.txt')).toBeInTheDocument()
  })
})

it('shows names and snippets safely, and badges', async () => {
  vi.mocked(searchDocuments).mockResolvedValue(
    answer('apple', [
      makeResult('<img src=x>apple.txt', {
        filename_highlighted: '&lt;img src=x&gt;<mark>apple</mark>.txt',
        status: 'failed',
      }),
      makeResult('raw', { filename_highlighted: '<script>x</script>', status: 'processing' }),
      makeResult('both.txt', {
        matched_in: ['name', 'content'],
        match_count: 2,
        hits: ['an <mark>apple</mark> pie', 'second'].map((snippet, index) => ({
          page_number: index + 1,
          score: 1,
          snippet,
        })),
      }),
    ]),
  )
  renderBox()
  await search('apple')

  const [first, raw, both] = options()
  expect(first).toHaveTextContent('<img src=x>apple.txt')
  expect(within(first).getByText('apple').tagName).toBe('MARK')
  expect(raw).toHaveTextContent('<script>x</script>')
  expect(document.querySelector('img, li script')).toBeNull()
  expect(within(first).getByText('Failed')).toBeInTheDocument()
  expect(within(first).queryByText('Content')).toBeNull()
  expect(within(raw).getByText('Processing')).toBeInTheDocument()
  for (const badge of ['Ready', 'Name', 'Content']) {
    expect(within(both).getByText(badge)).toBeInTheDocument()
  }
  expect(both).toHaveTextContent('an apple pie')
  expect(both).not.toHaveTextContent('second')
})

describe('keyboard', () => {
  const selected = () => options().findIndex((o) => o.getAttribute('aria-selected') === 'true')

  it('arrows move through the rows', async () => {
    renderBox()
    await search('apple')
    expect(selected()).toBe(-1)
    expect(box()).not.toHaveAttribute('aria-activedescendant')

    for (const index of [0, 1, 2, 0]) {
      press('ArrowDown')
      expect(selected()).toBe(index)
      expect(box()).toHaveAttribute('aria-activedescendant', options()[index].id)
    }
    press('ArrowUp')
    expect(selected()).toBe(2)
  })

  it('ArrowUp starts at the end', async () => {
    renderBox()
    await search('apple')
    press('ArrowUp')
    expect(selected()).toBe(2)
  })

  it.each([0, 1])('Enter opens the results (%d rows down)', async (downs) => {
    const currentUrl = renderBox()
    await search('apple pie')
    for (let n = 0; n < downs; n++) press('ArrowDown')
    fireEvent.submit(screen.getByRole('search')) // what Enter does in a browser
    await wait(0)

    expect(currentUrl()).toBe('/search?q=apple+pie')
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('Escape closes and keeps the text, ArrowDown opens again', async () => {
    renderBox()
    await search('apple')

    expect(press('Escape')).toBe(false) // stops the browser from emptying the box
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(box()).toHaveValue('apple')
    expect(box()).toHaveAttribute('aria-expanded', 'false')

    press('ArrowDown')
    expect(screen.getByRole('listbox')).toBeInTheDocument()
  })

  it('Escape before the request stops it', async () => {
    renderBox()
    type('apple')
    press('Escape')
    await wait(1000)
    expect(searchDocuments).not.toHaveBeenCalled()
  })
})

describe('mouse', () => {
  it.each([0, 2])('clicking row %d opens the results', async (index) => {
    const currentUrl = renderBox()
    await search('apple')
    fireEvent.click(options()[index])
    await wait(0)
    expect(currentUrl()).toBe('/search?q=apple')
  })

  it('clicking outside closes, clicking inside does not', async () => {
    renderBox()
    await search('apple')
    fireEvent.pointerDown(options()[0])
    expect(screen.getByRole('listbox')).toBeInTheDocument()
    fireEvent.pointerDown(screen.getByText('Elsewhere'))
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('leaving with Tab closes', async () => {
    renderBox()
    await search('apple')
    fireEvent.focusIn(screen.getByText('Elsewhere'))
    expect(screen.queryByRole('listbox')).toBeNull()
  })
})

describe('without results', () => {
  it('says that nothing matches', async () => {
    vi.mocked(searchDocuments).mockImplementation(async (q) => answer(q, []))
    renderBox()
    await search('apple')
    expect(screen.getByText('No documents match')).toBeInTheDocument()
  })

  it('shows an error with retry', async () => {
    vi.mocked(searchDocuments).mockRejectedValueOnce(new ApiError({ status: 500, message: 'x' }))
    renderBox()
    await search('apple')
    expect(screen.getByRole('alert')).toHaveTextContent('The search failed.')

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await wait(10)
    expect(screen.getByText('one.txt')).toBeInTheDocument()
  })

  it('waits when the rate limit is reached', async () => {
    vi.mocked(searchDocuments).mockRejectedValueOnce(
      new ApiError({ status: 429, message: 'x', retryAfter: 12 }),
    )
    renderBox()
    await search('apple')
    expect(screen.getByRole('alert')).toHaveTextContent('Too many searches, wait 12 seconds')

    await search('apples')
    await search('apples and')
    expect(searchDocuments).toHaveBeenCalledOnce()
    expect(screen.getByRole('alert')).toHaveTextContent('Too many searches')

    await wait(12000)
    await wait(10)
    expect(searchDocuments).toHaveBeenCalledTimes(2)
    expect(screen.getByText('one.txt')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('waits a few seconds if the server does not say how long', async () => {
    vi.mocked(searchDocuments).mockRejectedValue(new ApiError({ status: 429, message: 'x' }))
    renderBox()
    await search('apple')
    expect(screen.getByRole('alert')).toHaveTextContent('wait a few seconds')
  })
})
