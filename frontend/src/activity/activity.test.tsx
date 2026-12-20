import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../api/activity'
import { ApiError } from '../api/client'
import * as documentsApi from '../api/documents'
import type { Access, ActivityEvent, DocumentRead } from '../api/types'
import { AuthContext, type Auth } from '../auth/useAuth'
import Layout from '../components/Layout'
import { ToastProvider } from '../components/Toast'
import ActivityPage from '../pages/ActivityPage'
import DocumentsPage from '../pages/DocumentsPage'
import { handleEvent, parseEvent } from '../realtime/events'
import { readFilters, toQuery } from './filters'
import { describeEvent } from './sentences'

vi.mock('../api/documents')
vi.mock('../api/activity')

const ME = 'me@example.com'
const ANN = 'ann@example.com'
const BOB = 'bob@example.com'
const ID = '7c9e6679-7425-40de-944b-e07fc1f90ae7'
const OTHER_ID = '0b0f5e0e-6f0c-4c1e-9a55-0d8f7d3c2b11'

function makeEvent(values: Partial<ActivityEvent> = {}): ActivityEvent {
  return {
    id: crypto.randomUUID(),
    created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
    action: 'document.uploaded',
    document_id: ID,
    filename: 'a.pdf',
    actor_email: ME,
    target_email: null,
    details: {},
    ...values,
  }
}

function makeDocument(id: string, filename: string, access: Access = 'owner'): DocumentRead {
  return {
    id,
    filename,
    content_type: 'text/plain',
    size_bytes: 1,
    status: 'ready',
    error_message: null,
    page_count: 1,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    access,
  }
}

function makePage<T>(items: T[], total = items.length, offset = 0) {
  return { items, total, limit: 20, offset }
}

function renderApp(url = '/activity') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const router = createMemoryRouter(
    [
      {
        element: <Layout />,
        children: [
          { path: '/', element: <DocumentsPage /> },
          { path: '/activity', element: <ActivityPage /> },
        ],
      },
    ],
    { initialEntries: [url] },
  )
  const user = { id: 'me', email: ME, role: 'user', created_at: '' }
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <AuthContext value={{ user, logout: () => {} } as Auth}>
          <RouterProvider router={router} />
        </AuthContext>
      </ToastProvider>
    </QueryClientProvider>,
  )
  return {
    client,
    url: () => router.state.location.pathname + router.state.location.search,
    goBack: () => act(() => router.navigate(-1)),
  }
}

const lastQuery = () => vi.mocked(api.listActivity).mock.lastCall?.[0]

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(api.listActivity).mockResolvedValue(makePage([makeEvent()]))
  vi.mocked(api.listDocumentActivity).mockResolvedValue(makePage([makeEvent()]))
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(
    makePage([makeDocument(ID, 'a.pdf'), makeDocument(OTHER_ID, 'b.pdf')]),
  )
  vi.mocked(documentsApi.listSharedWithMe).mockResolvedValue(makePage([]))
})

describe('sentences', () => {
  const rename = { old_name: 'a.pdf', new_name: 'b.pdf' }
  const change = { old_permission: 'view', new_permission: 'edit' }

  it.each<[string, Partial<ActivityEvent>, string]>([
    ['document.uploaded', {}, 'You uploaded a.pdf'],
    ['document.renamed', { details: rename }, 'You renamed a.pdf to b.pdf'],
    ['document.renamed', { actor_email: ANN, details: rename }, `${ANN} renamed a.pdf to b.pdf`],
    ['document.renamed', {}, 'You renamed a.pdf'],
    ['document.deleted', {}, 'You deleted a.pdf'],
    ['document.downloaded', {}, 'You downloaded a.pdf'],
    ['document.downloaded', { actor_email: ANN }, `${ANN} downloaded a.pdf`],
    ['document.processed', { actor_email: null }, 'a.pdf finished processing'],
    ['document.failed', { actor_email: null }, 'a.pdf could not be processed'],
    [
      'share.added',
      { target_email: BOB, details: { permission: 'view' } },
      `You shared a.pdf with ${BOB} (can view)`,
    ],
    ['share.added', { target_email: BOB }, `You shared a.pdf with ${BOB}`],
    [
      'share.changed',
      { target_email: BOB, details: change },
      `You changed ${BOB} to can edit on a.pdf`,
    ],
    [
      'share.changed',
      { target_email: BOB, details: { new_permission: 7 } },
      `You changed the access of ${BOB} on a.pdf`,
    ],
    ['share.removed', { target_email: BOB }, `You removed ${BOB} from a.pdf`],
    ['share.left', { actor_email: BOB, target_email: BOB }, `${BOB} left a.pdf`],
    ['link.enabled', {}, 'You turned on link sharing for a.pdf'],
    ['link.regenerated', {}, 'You created a new link for a.pdf'],
    ['link.disabled', {}, 'You turned off the link for a.pdf'],
    ['link.downloaded', { actor_email: null }, 'Someone downloaded a.pdf using the link'],
    ['document.viewed', {}, 'You viewed a.pdf'],
    ['link.viewed', { actor_email: null }, 'Someone viewed a.pdf using the link'],
    ['document.eaten', {}, 'Something happened to a.pdf'],
    ['constructor', {}, 'Something happened to a.pdf'],
  ])('%s %j', (action, values, sentence) => {
    expect(describeEvent(makeEvent({ action, ...values }), ME)).toBe(sentence)
  })
})

describe('page', () => {
  it('lists the events', async () => {
    const html = '<img src=x onerror=alert(1)>.pdf'
    const event = makeEvent({ filename: html })
    vi.mocked(api.listActivity).mockResolvedValue(
      makePage([event, makeEvent({ actor_email: ANN, action: 'document.downloaded' })]),
    )
    renderApp()

    const list = await screen.findByRole('list', { name: 'Activity' })
    const [first, second] = within(list).getAllByRole('listitem')
    expect(first).toHaveTextContent(`You uploaded ${html}`)
    expect(second).toHaveTextContent(`${ANN} downloaded a.pdf`)
    expect(document.querySelector('img')).toBeNull()
    const time = within(first).getByText('5 minutes ago')
    expect(time.tagName).toBe('TIME')
    expect(time).toHaveAttribute('datetime', event.created_at)
    expect(time).toHaveAttribute('title', expect.stringMatching(/\d{4} at /))
    expect(screen.getByText('1–2 of 2 events')).toBeInTheDocument()
  })

  it('is linked from the header', async () => {
    const { url } = renderApp('/')
    await userEvent.click(screen.getByRole('link', { name: 'Activity' }))
    expect(url()).toBe('/activity')
    expect(await screen.findByText('You uploaded a.pdf')).toBeInTheDocument()
  })

  it('has a loading state', () => {
    vi.mocked(api.listActivity).mockReturnValue(new Promise(() => {}))
    renderApp()
    expect(screen.getByText('Loading activity…')).toBeInTheDocument()
  })

  it('has an empty state', async () => {
    vi.mocked(api.listActivity).mockResolvedValue(makePage([]))
    renderApp()
    expect(await screen.findByText('No activity yet')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Clear filters' })).toBeNull()
  })

  it('has another empty state with filters', async () => {
    vi.mocked(api.listActivity).mockImplementation(async ({ actions }) =>
      makePage(actions?.length ? [] : [makeEvent()]),
    )
    const { url } = renderApp('/activity?type=links')
    expect(await screen.findByText('No activity matches these filters')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(url()).toBe('/activity')
    expect(await screen.findByText('You uploaded a.pdf')).toBeInTheDocument()
    expect(screen.getByLabelText('Type')).toHaveValue('')
  })

  it.each([
    [500, 'The server has a problem.'],
    [429, 'Rate limit reached. Try again in 5 seconds.'],
  ])('has an error state with retry (%d)', async (status, message) => {
    vi.mocked(api.listActivity).mockRejectedValueOnce(new ApiError({ status, message }))
    renderApp()
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('You uploaded a.pdf')).toBeInTheDocument()
  })

  it('has pages', async () => {
    vi.mocked(api.listActivity).mockImplementation(async ({ offset }) =>
      makePage([makeEvent({ id: `${offset}`, filename: `from-${offset}` })], 21, offset),
    )
    const { url, goBack } = renderApp()
    await screen.findByText('You uploaded from-0')
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('You uploaded from-20')).toBeInTheDocument()
    expect(url()).toBe('/activity?page=2')
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled()

    await goBack()
    expect(await screen.findByText('You uploaded from-0')).toBeInTheDocument()
  })

  it('leaves a page that does not exist', async () => {
    vi.mocked(api.listActivity).mockImplementation(async ({ offset }) =>
      makePage(offset < 21 ? [makeEvent()] : [], 21, offset),
    )
    const { url } = renderApp('/activity?page=9')
    await waitFor(() => expect(url()).toBe('/activity?page=2'))
  })
})

describe('filters', () => {
  it('change the URL and the query, and go to the first page', async () => {
    const { url } = renderApp('/activity?page=2')
    expect(lastQuery()).toMatchObject({ limit: 20, offset: 20 })
    vi.mocked(api.listActivity).mockResolvedValue(makePage([makeEvent()], 50))

    await screen.findByRole('option', { name: 'b.pdf' })
    await userEvent.selectOptions(screen.getByLabelText('Document'), 'b.pdf')
    expect(url()).toBe(`/activity?document=${OTHER_ID}`)
    await waitFor(() => expect(lastQuery()).toMatchObject({ documentId: OTHER_ID, offset: 0 }))

    await userEvent.selectOptions(screen.getByLabelText('Type'), 'Downloads and views')
    expect(url()).toBe(`/activity?document=${OTHER_ID}&type=downloads`)
    fireEvent.change(screen.getByLabelText('From'), {
      target: { value: '2026-01-30' },
    })
    fireEvent.change(screen.getByLabelText('To'), {
      target: { value: '2026-01-31' },
    })
    expect(url()).toBe(
      `/activity?document=${OTHER_ID}&type=downloads&from=2026-01-30&to=2026-01-31`,
    )
    await waitFor(() =>
      expect(lastQuery()).toEqual({
        documentId: OTHER_ID,
        actions: ['document.downloaded', 'link.downloaded', 'document.viewed', 'link.viewed'],
        since: new Date(2026, 0, 30).toISOString(),
        until: new Date(2026, 1, 1).toISOString(), // the 31st is included
        limit: 20,
        offset: 0,
      }),
    )
  })

  it.each([
    ['Uploads and edits', ['document.uploaded', 'document.renamed', 'document.deleted']],
    ['Sharing', ['share.added', 'share.changed', 'share.removed', 'share.left']],
    ['Links', ['link.enabled', 'link.regenerated', 'link.disabled']],
    ['Processing', ['document.processed', 'document.failed']],
  ])('have the type "%s"', async (label, actions) => {
    renderApp()
    await userEvent.selectOptions(screen.getByLabelText('Type'), label)
    await waitFor(() => expect(lastQuery()?.actions).toEqual(actions))
    await userEvent.selectOptions(screen.getByLabelText('Type'), 'All')
    expect(screen.getByLabelText('Type')).toHaveValue('')
  })

  it('come from the URL', async () => {
    renderApp(`/activity?document=${ID}&type=sharing&from=2026-01-30&to=2026-01-31`)
    await screen.findByRole('option', { name: 'b.pdf' })
    expect(screen.getByLabelText('Document')).toHaveDisplayValue('a.pdf')
    expect(screen.getByLabelText('Type')).toHaveDisplayValue('Sharing')
    expect(screen.getByLabelText('From')).toHaveValue('2026-01-30')
    expect(screen.getByLabelText('To')).toHaveValue('2026-01-31')
  })

  it('know the name of a deleted document', async () => {
    const id = '11111111-1111-1111-1111-111111111111'
    vi.mocked(api.listActivity).mockResolvedValue(
      makePage([makeEvent({ document_id: id, filename: 'gone.pdf' })]),
    )
    renderApp(`/activity?document=${id}`)
    await screen.findByRole('option', { name: 'b.pdf' })
    expect(await screen.findByRole('option', { name: 'gone.pdf' })).toBeInTheDocument()
    expect(screen.getByLabelText('Document')).toHaveValue(id)
  })

  it('load all documents', async () => {
    vi.mocked(documentsApi.listDocuments).mockImplementation(async ({ offset }) =>
      makePage([makeDocument(`id-${offset}`, `from-${offset}.pdf`)], 201, offset),
    )
    renderApp()
    for (const offset of [0, 100, 200]) {
      expect(await screen.findByRole('option', { name: `from-${offset}.pdf` })).toBeInTheDocument()
    }
  })

  it.each([
    'document=x&type=eaten&from=yesterday&to=2026-02-31&page=0',
    'document=&type=toString&from=0002-01-01&to=2026-1-1&page=-1',
    'document=..%2Fusers&type=__proto__&from=9999-12-31&to=2026-13-01&page=1.5',
    'page=99999999999',
  ])('fall back to the defaults (%s)', (url) => {
    const filters = readFilters(new URLSearchParams(url))
    expect(filters).toEqual({
      document: '',
      group: '',
      from: '',
      to: '',
      page: 1,
    })
    expect(toQuery(filters)).toEqual({ actions: [], limit: 20, offset: 0 })
  })

  it('wait until a date is complete', () => {
    const { url } = renderApp()
    const from = screen.getByLabelText('From')
    for (const value of ['0002-01-30', '0020-01-30', '0202-01-30']) {
      fireEvent.change(from, { target: { value } })
      expect(from).toHaveValue(value)
      expect(url()).toBe('/activity')
    }
    fireEvent.change(from, { target: { value: '2026-01-30' } })
    expect(url()).toBe('/activity?from=2026-01-30')
    fireEvent.change(from, { target: { value: '' } })
    expect(url()).toBe('/activity')
  })
})

describe('dialog', () => {
  const open = async () => {
    const app = renderApp('/')
    const button = await screen.findByRole('button', {
      name: 'Activity of a.pdf',
    })
    await userEvent.click(button)
    return {
      ...app,
      button,
      dialog: screen.getByRole('dialog', { name: 'Activity for a.pdf' }),
    }
  }

  it('shows the latest events', async () => {
    const { dialog, button } = await open()
    expect(await within(dialog).findByText('You uploaded a.pdf')).toBeInTheDocument()
    expect(api.listDocumentActivity).toHaveBeenCalledWith(ID, 10, expect.anything())

    await userEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(button).toHaveFocus()
  })

  it('links to all events', async () => {
    const { dialog, url } = await open()
    await userEvent.click(within(dialog).getByRole('link', { name: 'View all activity' }))
    expect(url()).toBe(`/activity?document=${ID}`)
    expect(screen.queryByRole('dialog')).toBeNull()
    await waitFor(() => expect(lastQuery()?.documentId).toBe(ID))
  })

  it('has an error state with retry, and an empty state', async () => {
    vi.mocked(api.listDocumentActivity)
      .mockRejectedValueOnce(new ApiError({ status: 500, message: 'x' }))
      .mockResolvedValue(makePage([]))
    const { dialog } = await open()
    await userEvent.click(await within(dialog).findByRole('button', { name: 'Retry' }))
    expect(await within(dialog).findByText('No activity yet')).toBeInTheDocument()
  })

  it('is not for documents shared with me', async () => {
    vi.mocked(documentsApi.listSharedWithMe).mockResolvedValue(
      makePage([{ ...makeDocument(ID, 'a.pdf', 'edit'), owner_email: ANN }]),
    )
    renderApp('/')
    await userEvent.click(screen.getByRole('tab', { name: 'Shared with me' }))
    expect(await screen.findByRole('button', { name: 'Rename a.pdf' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Activity of a.pdf' })).toBeNull()
  })
})

it('is reloaded when something happens', async () => {
  const { client } = renderApp()
  await screen.findByText('You uploaded a.pdf')
  vi.mocked(api.listActivity).mockResolvedValue(
    makePage([makeEvent({ action: 'document.processed' })]),
  )
  const event = parseEvent({
    type: 'document.processed',
    data: { document_id: ID, filename: 'a.pdf', status: 'ready' },
  })
  if (!event) throw new Error('the event is invalid')
  act(() => handleEvent(event, client, { success: () => {}, error: () => {} }))

  expect(await screen.findByText('a.pdf finished processing')).toBeInTheDocument()
})
