import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import * as api from '../api/documents'
import type { DocumentRead, Page } from '../api/types'
import { AuthContext, type Auth } from '../auth/useAuth'
import { ToastProvider } from '../components/Toast'
import { StatusBadge } from '../documents/badges'
import UploadsProvider from '../documents/UploadsProvider'
import { useDocumentsPolling } from '../documents/queries'
import DocumentsPage from './DocumentsPage'

vi.mock('../api/documents')

function makeDocument(values: Partial<DocumentRead> = {}): DocumentRead {
  return {
    id: values.filename ?? '1',
    filename: 'notes.txt',
    content_type: 'text/plain',
    size_bytes: 2048,
    status: 'ready',
    error_message: null,
    page_count: 3,
    created_at: new Date(Date.now() - 2 * 3600 * 1000).toISOString(),
    updated_at: new Date().toISOString(),
    access: 'owner',
    ...values,
  }
}

function makePage<T extends DocumentRead>(items: T[], total = items.length, offset = 0): Page<T> {
  return { items, total, limit: 10, offset }
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <AuthContext value={{ user: null } as Auth}>
          <UploadsProvider>
            <DocumentsPage />
          </UploadsProvider>
        </AuthContext>
      </ToastProvider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(api.listDocuments).mockResolvedValue(makePage([makeDocument()]))
  vi.mocked(api.listSharedWithMe).mockResolvedValue(makePage([]))
})

describe('StatusBadge', () => {
  it('shows processing with a spinner', () => {
    render(<StatusBadge status="processing" error_message={null} />)
    expect(screen.getByText('Processing')).toHaveClass('bg-amber-100')
    expect(screen.getByTestId('spinner')).toBeInTheDocument()
  })

  it('shows ready', () => {
    render(<StatusBadge status="ready" error_message={null} />)
    expect(screen.getByText('Ready')).toHaveClass('bg-green-100')
  })

  it('shows failed with the reason', () => {
    render(<StatusBadge status="failed" error_message="The file is damaged" />)
    expect(screen.getByText('Failed')).toHaveClass('bg-red-100')
    expect(screen.getByText('The file is damaged')).toBeInTheDocument()
  })
})

describe('list', () => {
  it('shows the documents', async () => {
    const html = '<img src=x onerror=alert(1)>.pdf'
    vi.mocked(api.listDocuments).mockResolvedValue(
      makePage([makeDocument(), makeDocument({ filename: html, page_count: null })]),
    )
    renderPage()

    const row = await screen.findByRole('row', { name: /notes\.txt/ })
    for (const text of ['Text', '2 KB', 'Ready', '3', '2 hours ago']) {
      expect(within(row).getByText(text)).toBeInTheDocument()
    }
    expect(screen.getByRole('rowheader', { name: html })).toBeInTheDocument()
    expect(document.querySelector('img')).toBeNull()
    expect(screen.getByText('1–2 of 2 documents')).toBeInTheDocument()
  })

  it('shows cards on narrow screens', async () => {
    vi.spyOn(window, 'matchMedia').mockReturnValue({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    } as unknown as MediaQueryList)
    renderPage()

    expect(await screen.findByText('notes.txt')).toBeInTheDocument()
    expect(screen.queryByRole('table')).toBeNull()
  })

  it('has an empty state', async () => {
    vi.mocked(api.listDocuments).mockResolvedValue(makePage([]))
    renderPage()
    expect(await screen.findByText('No documents yet')).toBeInTheDocument()
  })

  it('has an error state with retry', async () => {
    vi.mocked(api.listDocuments).mockRejectedValueOnce(
      new ApiError({ status: 500, message: 'The server has a problem.' }),
    )
    renderPage()

    expect(await screen.findByRole('alert')).toHaveTextContent('The server has a problem.')
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('notes.txt')).toBeInTheDocument()
  })

  it('has pages', async () => {
    vi.mocked(api.listDocuments).mockImplementation(async ({ offset }) =>
      makePage([makeDocument({ filename: `from-${offset}.txt` })], 11, offset),
    )
    renderPage()

    expect(await screen.findByText('from-0.txt')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('from-10.txt')).toBeInTheDocument()
    expect(screen.getByText('11–11 of 11 documents')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()
  })

  it('leaves a page that no longer exists', async () => {
    let total = 11
    vi.mocked(api.listDocuments).mockImplementation(async ({ offset }) =>
      makePage(
        offset < total ? [makeDocument({ filename: `from-${offset}.txt` })] : [],
        total,
        offset,
      ),
    )
    vi.mocked(api.deleteDocument).mockImplementation(async () => {
      total = 10
    })
    renderPage()
    await screen.findByText('from-0.txt')
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))

    await userEvent.click(await screen.findByRole('button', { name: 'Delete from-10.txt' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }))

    expect(await screen.findByText('from-0.txt')).toBeInTheDocument()
  })

  it('only polls while something is processing', () => {
    const getInterval = useDocumentsPolling()
    const intervalFor = (...statuses: DocumentRead['status'][]) =>
      getInterval({
        state: {
          data: makePage(statuses.map((status) => makeDocument({ status }))),
        },
      })

    expect(intervalFor('ready', 'processing')).toBe(3000)
    expect(intervalFor('ready', 'failed')).toBe(false)
    expect(getInterval({ state: { data: undefined } })).toBe(false)
  })
})

describe('access', () => {
  it('decides which actions a shared document has', async () => {
    const shared = (['view', 'edit'] as const).map((access) => ({
      ...makeDocument({ filename: `${access}.txt`, access }),
      owner_email: 'owner@example.com',
    }))
    vi.mocked(api.listSharedWithMe).mockResolvedValue(makePage(shared))
    renderPage()
    await userEvent.click(screen.getByRole('tab', { name: 'Shared with me' }))

    const buttons = async (name: RegExp) =>
      within(await screen.findByRole('row', { name }))
        .getAllByRole('button')
        .map((button) => button.textContent)
    expect(await buttons(/view\.txt/)).toEqual(['View', 'Download', 'Leave'])
    expect(await buttons(/edit\.txt/)).toEqual(['View', 'Download', 'Rename', 'Leave'])
    expect(screen.getAllByText('owner@example.com')).toHaveLength(2)
    expect(screen.getByText('Can view')).toBeInTheDocument()
    expect(screen.queryByText(/Drop files/)).toBeNull()
  })

  it('gives the owner all actions', async () => {
    renderPage()
    for (const action of ['View', 'Download', 'Share', 'Rename', 'Delete']) {
      expect(await screen.findByRole('button', { name: `${action} notes.txt` })).toBeInTheDocument()
    }
  })
})

describe('view', () => {
  it.each([
    ['report.pdf', 'application/pdf'],
    ['notes.txt', 'text/plain'],
  ])('is offered for %s', async (filename, content_type) => {
    vi.mocked(api.listDocuments).mockResolvedValue(
      makePage([makeDocument({ filename, content_type })]),
    )
    renderPage()
    expect(await screen.findByRole('button', { name: `View ${filename}` })).toBeInTheDocument()
  })

  it('is not offered for DOCX', async () => {
    const content_type = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    vi.mocked(api.listDocuments).mockResolvedValue(
      makePage([makeDocument({ filename: 'letter.docx', content_type })]),
    )
    renderPage()
    expect(await screen.findByRole('button', { name: 'Download letter.docx' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'View letter.docx' })).toBeNull()
  })

  it('opens the file in the browser with inline=true', async () => {
    vi.mocked(api.getDownloadUrl).mockResolvedValue({
      url: 'http://files.test/x',
      expires_in: 1,
    })
    const links: HTMLAnchorElement[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      links.push(this)
    })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'View notes.txt' }))

    await waitFor(() => expect(links).toHaveLength(1))
    expect(api.getDownloadUrl).toHaveBeenCalledWith('1', { inline: true })
    expect(links[0]).toMatchObject({
      href: 'http://files.test/x',
      rel: 'noopener noreferrer',
    })
  })

  it('shows a toast when the server refuses', async () => {
    vi.mocked(api.getDownloadUrl).mockRejectedValue(
      new ApiError({
        status: 415,
        message: 'Only PDF and text files can be viewed in the browser',
      }),
    )
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'View notes.txt' }))
    expect(
      await screen.findByText(
        'Couldn’t open notes.txt: Only PDF and text files can be viewed in the browser',
      ),
    ).toBeInTheDocument()
  })
})

describe('rename', () => {
  async function startRenaming() {
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Rename notes.txt' }))
    const input = screen.getByRole('textbox', {
      name: 'New name for notes.txt',
    })
    await userEvent.clear(input)
    return input
  }

  it('shows the new name at once, and the old one again if it fails', async () => {
    let fail: (error: Error) => void = () => {}
    vi.mocked(api.renameDocument).mockReturnValue(
      new Promise((_, reject) => {
        fail = reject
      }),
    )
    await userEvent.type(await startRenaming(), 'plan{Enter}')

    expect(await screen.findByText('plan.txt')).toBeInTheDocument()
    expect(api.renameDocument).toHaveBeenCalledWith('1', 'plan.txt')
    act(() => fail(new ApiError({ status: 400, message: 'Invalid filename' })))

    expect(await screen.findByText('Couldn’t rename: Invalid filename')).toBeInTheDocument()
    expect(screen.getByText('notes.txt')).toBeInTheDocument()
  })

  it('can be cancelled with Escape', async () => {
    await userEvent.type(await startRenaming(), 'plan{Escape}')

    expect(screen.getByText('notes.txt')).toBeInTheDocument()
    expect(api.renameDocument).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Rename notes.txt' })).toHaveFocus()
  })
})

describe('delete', () => {
  it('asks first', async () => {
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Delete notes.txt' }))
    const dialog = screen.getByRole('dialog', { name: 'Delete notes.txt?' })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(api.deleteDocument).not.toHaveBeenCalled()

    await userEvent.click(screen.getByRole('button', { name: 'Delete notes.txt' }))
    vi.mocked(api.listDocuments).mockResolvedValue(makePage([]))
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }))

    expect(await screen.findByText('Deleted notes.txt')).toBeInTheDocument()
    expect(await screen.findByText('No documents yet')).toBeInTheDocument()
  })
})

it('downloads in a new tab', async () => {
  vi.mocked(api.getDownloadUrl).mockResolvedValue({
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
  await userEvent.click(await screen.findByRole('button', { name: 'Download notes.txt' }))

  await waitFor(() => expect(links).toHaveLength(1))
  expect(links[0]).toMatchObject({
    href: 'http://files.test/x',
    target: '_blank',
    rel: 'noopener noreferrer',
  })
})

describe('upload', () => {
  const file = (name: string) => new File(['x'], name)

  it('uploads one after another, and continues after an error', async () => {
    const running = vi.fn()
    let count = 0
    vi.mocked(api.uploadDocument).mockImplementation(async ({ name }) => {
      running(++count)
      await new Promise((resolve) => setTimeout(resolve, 5))
      count--
      if (name === 'b.txt') {
        throw new ApiError({ status: 429, message: 'Rate limit reached.' })
      }
      return makeDocument()
    })
    renderPage()
    await screen.findByText('notes.txt')

    fireEvent.drop(screen.getByText(/Drop files/), {
      dataTransfer: {
        files: ['a.txt', 'virus.exe', 'b.txt', 'c.txt'].map(file),
      },
    })

    expect(await screen.findByText('Uploaded c.txt')).toBeInTheDocument()
    expect(screen.getByText('Uploaded a.txt')).toBeInTheDocument()
    expect(screen.getByText('Only PDF, TXT and DOCX files can be uploaded.')).toBeInTheDocument()
    expect(screen.getByText('Rate limit reached.')).toBeInTheDocument()
    expect(running.mock.calls).toEqual([[1], [1], [1]]) // never two at once
  })

  it('works with the file picker, and refreshes the list', async () => {
    vi.mocked(api.uploadDocument).mockResolvedValue(makeDocument())
    renderPage()
    await screen.findByText('notes.txt')
    vi.mocked(api.listDocuments).mockResolvedValue(
      makePage([makeDocument({ filename: 'from-server.txt' })]),
    )

    await userEvent.upload(screen.getByLabelText(/Drop files/), [file('new.txt')])

    expect(await screen.findByText('from-server.txt')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss message' }))
    expect(screen.queryByText('Uploaded new.txt')).toBeNull()
  })

  it('is cancelled when logging out', async () => {
    let signal: AbortSignal | undefined
    vi.mocked(api.uploadDocument).mockImplementation((_, options) => {
      signal = options?.signal
      return new Promise(() => {})
    })
    const { unmount } = renderPage()
    await userEvent.upload(screen.getByLabelText(/Drop files/), [file('a.txt')])
    expect(signal?.aborted).toBe(false)

    unmount()

    expect(signal?.aborted).toBe(true)
  })
})

it('toasts disappear by themselves', async () => {
  vi.mocked(api.uploadDocument).mockResolvedValue(makeDocument())
  renderPage()
  await screen.findByText('notes.txt')
  vi.useFakeTimers()
  try {
    fireEvent.drop(screen.getByText(/Drop files/), {
      dataTransfer: { files: [new File(['x'], 'a.txt')] },
    })
    await act(() => vi.advanceTimersByTimeAsync(100))
    expect(screen.getByText('Uploaded a.txt').closest('[aria-live]')).not.toBeNull()
    await act(() => vi.advanceTimersByTimeAsync(5000))
    expect(screen.queryByText('Uploaded a.txt')).toBeNull()
  } finally {
    vi.useRealTimers()
  }
})
