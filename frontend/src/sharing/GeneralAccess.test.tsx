import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import * as api from '../api/links'
import * as sharesApi from '../api/shares'
import type { Access, DocumentLink } from '../api/types'
import { ToastProvider } from '../components/Toast'
import ShareDialog from './ShareDialog'

vi.mock('../api/links')
vi.mock('../api/shares')

const OFF: DocumentLink = { enabled: false, token: null }
const on = (token: string): DocumentLink => ({ enabled: true, token })
const urlOf = (token: string) => `${window.location.origin}/s/${token}`

/** What the server says from now on. */
function serverHas(link: DocumentLink) {
  vi.mocked(api.getLink).mockResolvedValue(link)
  return link
}

function renderDialog(access: Access = 'owner') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <ShareDialog
          document={{
            id: 'doc',
            filename: 'notes.txt',
            content_type: 'text/plain',
            size_bytes: 1,
            status: 'ready',
            error_message: null,
            page_count: 1,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
            access,
          }}
          onClose={() => {}}
        />
      </ToastProvider>
    </QueryClientProvider>,
  )
}

const select = () => screen.findByRole('combobox', { name: 'General access' })
const linkField = () => screen.queryByRole('textbox', { name: 'Link' })
const button = (name: string) => screen.getByRole('button', { name })

async function choose(option: RegExp) {
  await userEvent.selectOptions(await select(), await screen.findByRole('option', { name: option }))
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(sharesApi.listShares).mockResolvedValue([])
  serverHas(OFF)
})

describe('loading', () => {
  it('shows Restricted if the link is disabled', async () => {
    renderDialog()
    expect(await select()).toHaveDisplayValue('Restricted: only people you added')
    expect(linkField()).toBeNull()
  })

  it('shows the link if it is enabled', async () => {
    serverHas(on('abc.def'))
    renderDialog()
    expect(await select()).toHaveDisplayValue('Anyone with the link: view and download')
    expect(linkField()).toHaveValue(urlOf('abc.def'))
    expect(linkField()).toHaveAttribute('readonly')
  })

  it('has a loading state', () => {
    vi.mocked(api.getLink).mockReturnValue(new Promise(() => {}))
    renderDialog()
    expect(screen.getByText('Loading the link…')).toBeInTheDocument()
  })

  it('has an error state with retry', async () => {
    vi.mocked(api.getLink).mockRejectedValueOnce(new ApiError({ status: 500, message: 'E500' }))
    renderDialog()
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Couldn’t load the link. The server has a problem.',
    )
    await userEvent.click(button('Retry'))
    expect(await select()).toHaveValue('restricted')
  })

  it.each(['edit', 'view'] as const)('is only for the owner (%s)', async (access) => {
    renderDialog(access)
    expect(await screen.findByText('Only you, so far.')).toBeInTheDocument()
    expect(screen.queryByText('General access')).toBeNull()
    expect(api.getLink).not.toHaveBeenCalled()
  })
})

describe('turning on', () => {
  it('shows the link', async () => {
    let finish: (link: DocumentLink) => void = () => {}
    vi.mocked(api.enableLink).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    renderDialog()
    await choose(/Anyone/)

    await waitFor(async () => expect(await select()).toBeDisabled())
    expect(api.enableLink).toHaveBeenCalledExactlyOnceWith('doc')
    act(() => finish(serverHas(on('abc.def'))))

    await waitFor(() => expect(linkField()).toHaveValue(urlOf('abc.def')))
    expect(await select()).toBeEnabled()
    expect(api.getLink).toHaveBeenCalledTimes(2) // it was reloaded
  })

  it.each([
    [429, 'Rate limit reached. Try again in 5 seconds.', 'Rate limit reached. Try again in 5 seconds.'],
    [500, 'E500', 'The server has a problem. Try again in a moment.'],
  ])('explains errors (%d)', async (status, message, shown) => {
    vi.mocked(api.enableLink).mockRejectedValue(new ApiError({ status, message }))
    renderDialog()
    await choose(/Anyone/)

    expect(await screen.findByText(`Couldn’t turn on the link: ${shown}`)).toBeInTheDocument()
    await waitFor(async () => expect(await select()).toHaveValue('restricted'))
    expect(linkField()).toBeNull()
  })
})

describe('with a link', () => {
  beforeEach(() => {
    serverHas(on('old.x'))
  })

  it('copies it', async () => {
    const user = userEvent.setup() // has its own clipboard
    renderDialog()
    await select()
    await user.click(button('Copy link'))

    expect(await screen.findByText('Copied')).toBeInTheDocument()
    expect(await navigator.clipboard.readText()).toBe(urlOf('old.x'))
  })

  it('selects it if copying fails', async () => {
    const user = userEvent.setup()
    vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('not allowed'))
    renderDialog()
    await select()
    await user.click(button('Copy link'))

    expect(await screen.findByText(/^Couldn’t copy the link/)).toBeInTheDocument()
    const field = linkField() as HTMLInputElement
    expect(field).toHaveFocus()
    expect([field.selectionStart, field.selectionEnd]).toEqual([0, urlOf('old.x').length])
  })

  it('creates a new one after a confirmation', async () => {
    vi.mocked(api.regenerateLink).mockImplementation(async () => serverHas(on('new.x')))
    renderDialog()
    await select()
    await userEvent.click(button('Create new link'))
    const question = screen.getByRole('group', { name: /old link stops working immediately/ })
    expect(within(question).getByRole('button', { name: 'Cancel' })).toHaveFocus()
    await userEvent.click(within(question).getByRole('button', { name: 'Cancel' }))
    expect(api.regenerateLink).not.toHaveBeenCalled()
    expect(button('Create new link')).toHaveFocus()

    await userEvent.click(button('Create new link'))
    await userEvent.click(button('Create'))

    await waitFor(() => expect(linkField()).toHaveValue(urlOf('new.x')))
    expect(api.regenerateLink).toHaveBeenCalledExactlyOnceWith('doc')
    expect(screen.queryByRole('group')).toBeNull()
  })

  it('notices that it was turned off elsewhere', async () => {
    vi.mocked(api.regenerateLink).mockImplementation(async () => {
      serverHas(OFF)
      throw new ApiError({ status: 409, message: 'x' })
    })
    renderDialog()
    await select()
    await userEvent.click(button('Create new link'))
    await userEvent.click(button('Create'))

    expect(await screen.findByText(/turned off in the meantime/)).toBeInTheDocument()
    await waitFor(() => expect(linkField()).toBeNull())
  })

  it('turns it off after a confirmation', async () => {
    vi.mocked(api.disableLink).mockImplementation(async () => {
      serverHas(OFF)
    })
    renderDialog()
    await choose(/Restricted/)
    await userEvent.click(button('Cancel'))
    expect(await select()).toHaveValue('anyone')
    expect(api.disableLink).not.toHaveBeenCalled()

    await choose(/Restricted/)
    await userEvent.click(button('Turn off'))

    await waitFor(() => expect(linkField()).toBeNull())
    expect(api.disableLink).toHaveBeenCalledExactlyOnceWith('doc')
    expect(await select()).toHaveValue('restricted')
    expect(await select()).toHaveFocus()
  })

  it('stays on if turning it off fails', async () => {
    vi.mocked(api.disableLink).mockRejectedValue(new ApiError({ status: 500, message: 'x' }))
    renderDialog()
    await choose(/Restricted/)
    await userEvent.click(button('Turn off'))

    expect(await screen.findByText(/^Couldn’t turn off the link/)).toBeInTheDocument()
    await waitFor(async () => expect(await select()).toHaveValue('anyone'))
    expect(linkField()).toHaveValue(urlOf('old.x'))
  })
})
