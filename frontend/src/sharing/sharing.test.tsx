import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import * as documentsApi from '../api/documents'
import * as linksApi from '../api/links'
import * as api from '../api/shares'
import type { Access, Share } from '../api/types'
import { AuthContext, type Auth } from '../auth/useAuth'
import { ToastProvider } from '../components/Toast'
import UploadsProvider from '../documents/UploadsProvider'
import DocumentsPage from '../pages/DocumentsPage'

vi.mock('../api/documents')
vi.mock('../api/links')
vi.mock('../api/shares')

const me = {
  id: 'me',
  email: 'me@example.com',
  role: 'user',
  created_at: '2026-01-01T00:00:00Z',
}

function makeDocument(access: Access) {
  return {
    id: 'doc',
    filename: 'notes.txt',
    content_type: 'text/plain',
    size_bytes: 1,
    status: 'ready' as const,
    error_message: null,
    page_count: 1,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    access,
    owner_email: 'owner@example.com',
  }
}

function makeShare(name: string, permission: Share['permission'] = 'view'): Share {
  return {
    user_id: name,
    email: `${name}@example.com`,
    permission,
    created_at: '2026-01-01T00:00:00Z',
  }
}

function makePage<T>(items: T[]) {
  return { items, total: items.length, limit: 10, offset: 0 }
}

function apiError(status: number, detail: string) {
  return new ApiError({ status, message: detail, detail })
}

let invalidated: unknown[]

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const invalidate = client.invalidateQueries.bind(client)
  vi.spyOn(client, 'invalidateQueries').mockImplementation((filters, options) => {
    invalidated.push(filters?.queryKey?.[0])
    return invalidate(filters, options)
  })
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <AuthContext value={{ user: me } as Auth}>
          <UploadsProvider>
            <DocumentsPage />
          </UploadsProvider>
        </AuthContext>
      </ToastProvider>
    </QueryClientProvider>,
  )
}

function expectRefreshed() {
  expect(invalidated).toEqual(expect.arrayContaining(['shares', 'documents', 'search']))
}

async function openDialog() {
  renderPage()
  await userEvent.click(await screen.findByRole('button', { name: 'Share notes.txt' }))
  return screen.getByRole('dialog', { name: 'Share notes.txt' })
}

const emailField = () => screen.getByRole('textbox', { name: 'Email' })
const shareButton = () => screen.getByRole('button', { name: 'Share' })

async function submit(email: string) {
  await waitFor(() => expect(shareButton()).toBeEnabled())
  await userEvent.type(emailField(), `${email}{Enter}`)
}

beforeEach(() => {
  vi.resetAllMocks()
  invalidated = []
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(makePage([makeDocument('owner')]))
  vi.mocked(documentsApi.listSharedWithMe).mockResolvedValue(makePage([]))
  vi.mocked(api.listShares).mockResolvedValue([])
  vi.mocked(linksApi.getLink).mockResolvedValue({
    enabled: false,
    token: null,
  })
})

describe('dialog', () => {
  it('opens, closes with Escape and returns the focus', async () => {
    const dialog = await openDialog()
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(emailField()).toHaveFocus()

    await userEvent.keyboard('{Escape}')

    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('button', { name: 'Share notes.txt' })).toHaveFocus()
  })

  it('closes with the button', async () => {
    await openDialog()
    await userEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})

describe('list', () => {
  it('has a loading state', async () => {
    vi.mocked(api.listShares).mockReturnValue(new Promise(() => {}))
    await openDialog()
    expect(screen.getByText('Loading who has access…')).toBeInTheDocument()
    expect(shareButton()).toBeDisabled()
  })

  it('has an empty state', async () => {
    await openDialog()
    expect(await screen.findByText('Only you, so far.')).toBeInTheDocument()
  })

  it('has an error state with retry', async () => {
    vi.mocked(api.listShares)
      .mockRejectedValueOnce(apiError(500, 'Error 500'))
      .mockResolvedValue([makeShare('ann')])
    const dialog = await openDialog()

    const retry = await within(dialog).findByRole('button', { name: 'Retry' })
    expect(dialog).toHaveTextContent('Couldn’t load who has access. The server has a problem.')
    expect(dialog).not.toHaveTextContent('500')
    await userEvent.click(retry)
    expect(await screen.findByText('ann@example.com')).toBeInTheDocument()
  })
})

describe('sharing', () => {
  it.each([
    ['', 'Enter an email address.'],
    ['bob@', 'Enter a complete email address, like name@example.com.'],
    ['ANN@example.com', 'Already shared with this person. Change their access below.'],
  ])('checks the email "%s"', async (email, message) => {
    vi.mocked(api.listShares).mockResolvedValue([makeShare('ann')])
    await openDialog()
    await submit(email)

    expect(emailField()).toBeInvalid()
    expect(emailField()).toHaveAccessibleDescription(message)
    expect(api.createShare).not.toHaveBeenCalled()
  })

  it('shares', async () => {
    let finish: (share: Share) => void = () => {}
    vi.mocked(api.createShare).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    const dialog = await openDialog()
    await userEvent.selectOptions(screen.getByLabelText('Permission'), 'Edit')
    await submit('bob@example.com')

    expect(await screen.findByRole('button', { name: 'Sharing…' })).toBeDisabled()
    expect(api.createShare).toHaveBeenCalledExactlyOnceWith('doc', 'bob@example.com', 'edit')
    expect(emailField()).toHaveAttribute('readonly')

    vi.mocked(api.listShares).mockResolvedValue([makeShare('bob', 'edit')])
    act(() => finish(makeShare('bob', 'edit')))

    // The toast is inside the dialog, because the rest of the page can't be used.
    expect(
      await within(dialog).findByText('Shared notes.txt with bob@example.com'),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Permission for bob@example.com')).toHaveValue('edit')
    await waitFor(() => expect(emailField()).toHaveValue(''))
    expect(emailField()).toHaveFocus()
    expectRefreshed()
  })

  it.each([
    [404, 'No user with that email', 'No DocuVault account uses this email address.'],
    [
      400,
      'You can’t share a document with yourself',
      'You already own this document. Enter someone else’s email address.',
    ],
    [422, 'email: bad', 'This email address isn’t valid.'],
  ])('explains a problem with the email (%d)', async (status, detail, message) => {
    vi.mocked(api.createShare).mockRejectedValue(apiError(status, detail))
    await openDialog()
    await submit('bob@example.com')

    await waitFor(() => expect(emailField()).toHaveAccessibleDescription(message))
    expect(emailField()).toHaveValue('bob@example.com')
    await userEvent.type(emailField(), 'x')
    expect(emailField()).toBeValid()
  })

  it.each([
    [429, 'Rate limit reached. Try again in 5 seconds.', /Try again in 5 seconds/],
    [404, 'Document not found', /This document no longer exists/],
    [403, 'x', /Only the owner/],
    [0, 'Can’t reach the server.', /Can’t reach the server/],
    [503, 'Error 503', /^The server has a problem/],
  ])('explains other errors (%d)', async (status, detail, message) => {
    vi.mocked(api.createShare).mockRejectedValue(apiError(status, detail))
    await openDialog()
    await submit('bob@example.com')

    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    expect(emailField()).toBeValid()
  })
})

describe('changing a share', () => {
  beforeEach(() => {
    vi.mocked(api.listShares).mockResolvedValue([makeShare('ann'), makeShare('bob')])
  })
  const select = () => screen.findByLabelText('Permission for ann@example.com')

  it('changes the permission', async () => {
    vi.mocked(api.changeShare).mockImplementation(async () => {
      vi.mocked(api.listShares).mockResolvedValue([makeShare('ann', 'edit'), makeShare('bob')])
      return makeShare('ann', 'edit')
    })
    await openDialog()
    await userEvent.selectOptions(await select(), 'Edit')

    expect(
      await screen.findByText('ann@example.com can now edit this document'),
    ).toBeInTheDocument()
    expect(api.changeShare).toHaveBeenCalledWith('doc', 'ann@example.com', 'edit')
    expect(await select()).toHaveValue('edit')
    expectRefreshed()
  })

  it('goes back to the old permission if it fails', async () => {
    vi.mocked(api.changeShare).mockRejectedValue(apiError(429, 'Rate limit reached.'))
    await openDialog()
    await userEvent.selectOptions(await select(), 'Edit')

    expect(
      await screen.findByText('Couldn’t change access for ann@example.com: Rate limit reached.'),
    ).toBeInTheDocument()
    await waitFor(async () => expect(await select()).toHaveValue('view'))
  })

  it.each([
    ['removes', undefined],
    ['accepts that they have left already', apiError(404, 'Share not found')],
  ])('%s', async (_name, error) => {
    vi.mocked(api.removeShare).mockImplementation(async () => {
      vi.mocked(api.listShares).mockResolvedValue([makeShare('bob')])
      if (error) throw error
    })
    await openDialog()
    await userEvent.click(await screen.findByRole('button', { name: 'Remove ann@example.com' }))

    expect(await screen.findByText('Removed ann@example.com')).toBeInTheDocument()
    expect(api.removeShare).toHaveBeenCalledWith('doc', 'ann')
    expect(screen.queryByText('ann@example.com')).toBeNull()
    expect(screen.getByText('bob@example.com')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Who has access' })).toHaveFocus()
    expectRefreshed()
  })

  it('says why removing failed', async () => {
    vi.mocked(api.removeShare).mockRejectedValue(apiError(500, 'x'))
    await openDialog()
    await userEvent.click(await screen.findByRole('button', { name: 'Remove ann@example.com' }))

    expect(
      await screen.findByText(/^Couldn’t remove ann@example.com: The server has a problem/),
    ).toBeInTheDocument()
    expect(screen.getByText('ann@example.com')).toBeInTheDocument()
  })
})

describe('shared with me', () => {
  async function openTab(access: Access = 'view') {
    vi.mocked(documentsApi.listSharedWithMe).mockResolvedValue(makePage([makeDocument(access)]))
    renderPage()
    await userEvent.click(screen.getByRole('tab', { name: 'Shared with me' }))
    return screen.findByRole('row', { name: /notes\.txt/ })
  }

  it.each([
    ['view', 'Can view', ['View', 'Download', 'Leave']],
    ['edit', 'Can edit', ['View', 'Download', 'Rename', 'Leave']],
  ] as const)('only has the allowed actions (%s)', async (access, label, actions) => {
    const row = within(await openTab(access))
    expect(row.getAllByRole('button').map((button) => button.textContent)).toEqual(actions)
    expect(row.getByText(label)).toBeInTheDocument()
    expect(row.getByText('owner@example.com')).toBeInTheDocument()
  })

  it('leaves after a confirmation', async () => {
    vi.mocked(api.leaveDocument).mockImplementation(async () => {
      vi.mocked(documentsApi.listSharedWithMe).mockResolvedValue(makePage([]))
    })
    await openTab()
    const leave = screen.getByRole('button', { name: 'Leave notes.txt' })
    await userEvent.click(leave)
    const dialog = screen.getByRole('dialog', { name: 'Leave notes.txt?' })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(api.leaveDocument).not.toHaveBeenCalled()
    expect(leave).toHaveFocus()

    await userEvent.click(leave)
    await userEvent.click(screen.getByRole('button', { name: 'Leave' }))

    expect(await screen.findByText('Left notes.txt')).toBeInTheDocument()
    expect(await screen.findByText('Nothing shared with you yet')).toBeInTheDocument()
    expect(api.leaveDocument).toHaveBeenCalledWith('doc', 'me')
    expectRefreshed()
  })

  it('says why leaving failed', async () => {
    vi.mocked(api.leaveDocument).mockRejectedValue(apiError(429, 'Rate limit reached.'))
    await openTab()
    await userEvent.click(screen.getByRole('button', { name: 'Leave notes.txt' }))
    await userEvent.click(screen.getByRole('button', { name: 'Leave' }))

    expect(
      await screen.findByText('Couldn’t leave notes.txt: Rate limit reached.'),
    ).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  })
})
