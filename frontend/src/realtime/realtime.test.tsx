import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen } from '@testing-library/react'
import { StrictMode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { session } from '../api/client'
import * as documentsApi from '../api/documents'
import type { DocumentRead, SharedDocumentRead } from '../api/types'
import { AuthContext, type Auth } from '../auth/useAuth'
import { ToastProvider } from '../components/Toast'
import DocumentList from '../documents/DocumentList'
import type { DocumentView } from '../documents/queries'
import ConnectionIndicator from './ConnectionIndicator'
import { parseEvent } from './events'
import NotificationsProvider from './NotificationsProvider'

vi.mock('../api/documents')

class FakeSocket {
  static all: FakeSocket[] = []
  static get last() {
    return FakeSocket.all[FakeSocket.all.length - 1]
  }

  url: string
  sent: unknown[] = []
  closed = false
  onopen: (() => void) | null = null
  onmessage: ((event: { data: unknown }) => void) | null = null
  onclose: ((event: { code: number }) => void) | null = null

  constructor(url: string) {
    this.url = url
    FakeSocket.all.push(this)
  }

  send(text: string) {
    this.sent.push(JSON.parse(text))
  }

  close() {
    this.closed = true
  }

  // What the server does:

  open() {
    act(() => this.onopen?.())
  }

  receive(message: unknown) {
    act(() => this.onmessage?.({ data: JSON.stringify(message) }))
  }

  serverCloses(code: number) {
    act(() => this.onclose?.({ code }))
  }

  becomeLive() {
    this.open()
    this.receive({ type: 'ready', user_id: 'me' })
  }
}

const me = { id: 'me', email: 'me@example.com', role: 'user', created_at: '2026-01-01' }
const logout = vi.fn()

function makeDocument(status: DocumentRead['status']): SharedDocumentRead {
  return {
    id: 'doc',
    filename: 'notes.txt',
    content_type: 'text/plain',
    size_bytes: 1,
    status,
    error_message: null,
    page_count: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    access: 'owner',
    owner_email: 'ann@example.com',
  }
}

/** What the server has from now on. */
function serverHas(...items: SharedDocumentRead[]) {
  const page = { items, total: items.length, limit: 10, offset: 0 }
  vi.mocked(documentsApi.listDocuments).mockResolvedValue(page)
  vi.mocked(documentsApi.listSharedWithMe).mockResolvedValue(page)
}

const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
const sockets = () => FakeSocket.all.length
const fetches = () => vi.mocked(documentsApi.listDocuments).mock.calls.length

function makeTree(client: QueryClient, user: typeof me | null, view: DocumentView) {
  return (
    <StrictMode>
      <QueryClientProvider client={client}>
        <ToastProvider>
          <AuthContext value={{ user, logout: logout as () => void } as Auth}>
            <NotificationsProvider>
              <ConnectionIndicator />
              <DocumentList view={view} />
            </NotificationsProvider>
          </AuthContext>
        </ToastProvider>
      </QueryClientProvider>
    </StrictMode>
  )
}

async function start(view: DocumentView = 'mine') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const invalidate = vi.spyOn(client, 'invalidateQueries')
  const { rerender, unmount } = render(makeTree(client, me, view))
  await wait(1)
  return {
    unmount,
    logOut: () => rerender(makeTree(client, null, view)),
    invalidated: () => invalidate.mock.calls.map(([filters]) => filters?.queryKey?.[0]),
    forget: () => invalidate.mockClear(),
  }
}

async function startLive(view?: DocumentView) {
  const page = await start(view)
  FakeSocket.last.becomeLive()
  await wait(1)
  page.forget()
  return page
}

function setPage({ hidden = false, online = true }) {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(hidden ? 'hidden' : 'visible')
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(online)
  act(() => {
    document.dispatchEvent(new Event('visibilitychange'))
    window.dispatchEvent(new Event(online ? 'online' : 'offline'))
  })
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.useFakeTimers()
  vi.spyOn(Math, 'random').mockReturnValue(1) // the longest delays
  vi.stubGlobal('WebSocket', FakeSocket)
  FakeSocket.all = []
  session.setToken('my-token')
  serverHas(makeDocument('processing'))
})

afterEach(() => {
  setPage({}) // react-query also remembers if it's offline or hidden
  vi.useRealTimers()
})

describe('connecting', () => {
  it('logs in, and is live after the answer', async () => {
    await start()
    expect(FakeSocket.last.url).toBe(`ws://${window.location.host}/api/ws/notifications`)
    expect(FakeSocket.last.sent).toEqual([])
    expect(screen.getByText('Connecting')).toBeInTheDocument()

    FakeSocket.last.open()
    expect(FakeSocket.last.sent).toEqual([{ type: 'auth', token: 'my-token' }])
    expect(screen.queryByText('Live')).toBeNull()

    FakeSocket.last.receive({ type: 'ready', user_id: 'me' })
    expect(screen.getByText('Live')).toBeInTheDocument()
  })

  it('opens only one socket in StrictMode', async () => {
    await start()
    await wait(100)
    expect(sockets()).toBe(1)
  })

  it('closes when logging out', async () => {
    const { logOut } = await startLive()
    logOut()
    expect(FakeSocket.last.closed).toBe(true)
    await wait(120_000)
    expect(sockets()).toBe(1)
  })

  it('closes when leaving, even while waiting to reconnect', async () => {
    const { unmount } = await startLive()
    FakeSocket.last.serverCloses(1006)
    unmount()
    await wait(120_000)
    expect(sockets()).toBe(1)
  })

  it('does nothing without a token', async () => {
    session.clear()
    await start()
    expect(sockets()).toBe(0)
    expect(screen.getByText('Offline')).toBeInTheDocument()
    expect(logout).not.toHaveBeenCalled()
  })
})

describe('reconnecting', () => {
  /** Waits until the next socket is opened. It must take this long. */
  async function expectReconnectAfter(ms: number) {
    const before = sockets()
    await wait(ms - 1)
    expect(sockets()).toBe(before)
    await wait(1)
    expect(sockets()).toBe(before + 1)
  }

  it('waits longer each time, up to a limit', async () => {
    await start()
    for (const seconds of [1, 2, 4, 8, 16, 30, 30]) {
      FakeSocket.last.serverCloses(1006)
      expect(screen.getByText('Reconnecting')).toBeInTheDocument()
      await expectReconnectAfter(seconds * 1000)
    }
  })

  it('waits for a random time', async () => {
    vi.mocked(Math.random).mockReturnValue(0)
    await start()
    FakeSocket.last.serverCloses(1006)
    await expectReconnectAfter(500)
  })

  it('starts over after a stable connection only', async () => {
    await start()
    FakeSocket.last.serverCloses(1006)
    await expectReconnectAfter(1000)
    FakeSocket.last.becomeLive()
    await wait(5000) // not stable
    FakeSocket.last.serverCloses(1011)
    await expectReconnectAfter(2000)

    FakeSocket.last.becomeLive()
    await wait(10_000)
    FakeSocket.last.serverCloses(1011)
    await expectReconnectAfter(1000)
  })

  it('logs out after 4401', async () => {
    await start()
    FakeSocket.last.open()
    FakeSocket.last.serverCloses(4401)
    expect(logout).toHaveBeenCalledOnce()
    await wait(120_000)
    expect(sockets()).toBe(1)
  })

  it('gives up after 4400', async () => {
    await startLive()
    FakeSocket.last.serverCloses(4400)
    expect(screen.getByText('Offline')).toBeInTheDocument()
    setPage({})
    await wait(120_000)
    expect(sockets()).toBe(1)
    expect(logout).not.toHaveBeenCalled()
  })

  it.each([4429, 1013])('waits long after %d, also when coming back', async (code) => {
    vi.mocked(Math.random).mockReturnValue(0)
    await start()
    FakeSocket.last.serverCloses(code)
    await wait(10_000)
    setPage({ hidden: true })
    setPage({ hidden: false })
    await expectReconnectAfter(20_000)
  })

  it('reloads everything', async () => {
    const { invalidated, forget } = await startLive()
    FakeSocket.last.serverCloses(1006)
    await wait(1000)
    forget()
    const before = fetches()
    FakeSocket.last.becomeLive()
    await wait(1)

    expect(invalidated()).toEqual(['documents', 'shares', 'search', 'activity'])
    expect(fetches()).toBe(before + 1)
  })

  it('notices a connection that only looks open', async () => {
    await startLive()
    await wait(30_000)
    expect(FakeSocket.last.sent.at(-1)).toEqual({ type: 'ping' })
    FakeSocket.last.receive({ type: 'pong' })
    await wait(29_000)
    expect(screen.getByText('Live')).toBeInTheDocument()

    await wait(11_000) // no answer to the second ping
    expect(FakeSocket.all[0].closed).toBe(true)
    expect(screen.getByText('Reconnecting')).toBeInTheDocument()
  })

  it('notices that the server does not answer the login', async () => {
    await start()
    FakeSocket.last.open()
    await wait(9_999) // 10 seconds since it was created
    expect(FakeSocket.last.closed).toBe(true)
    await expectReconnectAfter(1000)
  })

  it('ignores a socket that was replaced', async () => {
    await start()
    const old = FakeSocket.last
    setPage({ hidden: true })
    old.becomeLive()
    old.serverCloses(4401)
    expect(old.sent).toEqual([])
    expect(logout).not.toHaveBeenCalled()
    expect(screen.queryByText('Live')).toBeNull()
  })
})

describe('pausing', () => {
  it.each([
    ['hidden', { hidden: true }, 'Reconnecting'],
    ['offline', { online: false }, 'Offline'],
  ])('pauses a live connection while %s', async (_name, values, label) => {
    await startLive()
    setPage(values)
    expect(FakeSocket.last.closed).toBe(true)
    expect(screen.getByText(label)).toBeInTheDocument()
    await wait(120_000)
    expect(sockets()).toBe(1)

    setPage({})
    await wait(1)
    expect(sockets()).toBe(2)
    FakeSocket.last.becomeLive()
    expect(screen.getByText('Live')).toBeInTheDocument()
  })

  it.each([{ hidden: true }, { online: false }])('does not reconnect while %o', async (values) => {
    await start()
    FakeSocket.last.serverCloses(1006)
    setPage(values)
    await wait(120_000)
    expect(sockets()).toBe(1)
  })
})

describe('events', () => {
  function processed(status: string) {
    return {
      id: '1',
      type: 'document.processed',
      timestamp: '2026-01-01T00:00:00Z',
      data: {
        document_id: 'doc',
        filename: 'notes.txt',
        status,
        page_count: 7,
        error_message: status === 'failed' ? 'It is damaged' : null,
      },
    }
  }

  const shared = {
    type: 'document.shared',
    data: {
      document_id: 'doc',
      filename: 'notes.txt',
      permission: 'edit',
      shared_by: 'ann@example.com',
    },
  }

  it('shows that a document is ready', async () => {
    const { invalidated } = await startLive()
    expect(screen.getByText('Processing')).toBeInTheDocument()
    // The list isn't reloaded in time, so this is only from the event.
    vi.mocked(documentsApi.listDocuments).mockReturnValue(new Promise(() => {}))
    FakeSocket.last.receive(processed('ready'))
    await wait(1)

    expect(screen.getByText('Ready')).toBeInTheDocument()
    expect(screen.getByText('7')).toBeInTheDocument()
    expect(screen.getByText('notes.txt is ready')).toBeInTheDocument()
    expect(invalidated()).toEqual(['documents', 'shares', 'search', 'activity'])
  })

  it('shows that a document failed', async () => {
    await startLive()
    serverHas({ ...makeDocument('failed'), error_message: 'It is damaged' })
    FakeSocket.last.receive(processed('failed'))
    await wait(1)

    expect(screen.getByText('Failed')).toBeInTheDocument()
    expect(screen.getByText('It is damaged')).toBeInTheDocument()
    expect(screen.getByText('notes.txt couldn’t be processed')).toBeInTheDocument()
  })

  it('shows a document that was shared, and removes it again', async () => {
    serverHas()
    const { invalidated } = await startLive('shared')
    serverHas({ ...makeDocument('ready'), access: 'edit' })
    FakeSocket.last.receive(shared)
    await wait(1)

    expect(screen.getByText('ann@example.com shared notes.txt with you')).toBeInTheDocument()
    expect(screen.getByText('Can edit')).toBeInTheDocument()
    expect(invalidated()).toEqual(['documents', 'shares', 'search', 'activity'])

    FakeSocket.last.receive(shared) // now only the permission can have changed
    expect(screen.getByText('You can now edit notes.txt')).toBeInTheDocument()

    serverHas()
    const { document_id, filename } = shared.data
    FakeSocket.last.receive({ type: 'document.share_revoked', data: { document_id, filename } })
    await wait(1)
    expect(screen.getByText('Nothing shared with you yet')).toBeInTheDocument()
  })

  /** Makes the lists stay as they are, so that changes are only from events. */
  function stopReloading() {
    vi.mocked(documentsApi.listDocuments).mockReturnValue(new Promise(() => {}))
    vi.mocked(documentsApi.listSharedWithMe).mockReturnValue(new Promise(() => {}))
  }

  it('finishes the processing of a document shared with me', async () => {
    serverHas({ ...makeDocument('processing'), access: 'view' })
    await startLive('shared')
    expect(screen.getByText('Processing')).toBeInTheDocument()
    stopReloading()
    FakeSocket.last.receive(processed('ready'))
    await wait(1)

    expect(screen.queryByText('Processing')).toBeNull()
    expect(screen.getByText('Ready')).toBeInTheDocument()
  })

  it.each(['mine', 'shared'] as const)('renames and removes documents (%s)', async (view) => {
    const other = { ...makeDocument('ready'), id: 'other', filename: 'other.txt' }
    serverHas(makeDocument('ready'), other)
    const { invalidated } = await startLive(view)
    stopReloading()

    FakeSocket.last.receive({
      type: 'document.renamed',
      data: { document_id: 'doc', filename: 'plan.txt', old_filename: 'notes.txt' },
    })
    await wait(1)
    expect(screen.getByRole('rowheader', { name: 'plan.txt' })).toBeInTheDocument()
    expect(screen.queryByText('notes.txt')).toBeNull()
    expect(invalidated()).toContain('activity')

    FakeSocket.last.receive({
      type: 'document.deleted',
      data: { document_id: 'doc', filename: 'plan.txt' },
    })
    await wait(1)
    expect(screen.queryByText('plan.txt')).toBeNull()
    expect(screen.getByRole('rowheader', { name: 'other.txt' })).toBeInTheDocument()
    expect(screen.getByText('1–1 of 1 document')).toBeInTheDocument()
  })

  it('ignores what it does not understand', async () => {
    const { invalidated } = await startLive()
    for (const data of ['', '{', 'null', '[]', '1', '{"type": "x"}', new Blob(['x']), undefined]) {
      act(() => FakeSocket.last.onmessage?.({ data }))
    }
    FakeSocket.last.receive({ ...shared, type: 'document.eaten' })
    await wait(1)

    expect(invalidated()).toEqual([])
    expect(screen.getByText('Live')).toBeInTheDocument()
    FakeSocket.last.receive(processed('ready'))
    await wait(1)
    expect(screen.getByText('notes.txt is ready')).toBeInTheDocument()
  })

  it('ignores events before the login is confirmed', async () => {
    await start()
    FakeSocket.last.open()
    FakeSocket.last.receive(processed('ready'))
    expect(screen.queryByText('notes.txt is ready')).toBeNull()
  })

  it.each([
    null,
    'text',
    {},
    { type: 'document.processed' },
    { type: 'document.processed', data: null },
    { type: 'document.processed', data: { document_id: 1, filename: 'x', status: 'ready' } },
    { type: 'document.processed', data: { document_id: 'x', status: 'ready' } },
    processed('exploded'),
    { ...shared, data: { ...shared.data, permission: 'owner' } },
    { ...shared, data: { ...shared.data, shared_by: null } },
    { type: 'document.renamed', data: { document_id: 'doc' } },
    { type: 'document.deleted', data: { filename: 'x' } },
  ])('rejects the unexpected shape %j', (message) => {
    expect(parseEvent(message)).toBeNull()
  })
})

describe('polling', () => {
  it('only runs while there is no live connection', async () => {
    await start()
    let before = fetches()
    await wait(6100)
    expect(fetches()).toBe(before + 2)

    FakeSocket.last.becomeLive()
    await wait(1)
    before = fetches()
    await wait(20_000)
    expect(fetches()).toBe(before)

    FakeSocket.last.serverCloses(4400) // no reconnect
    await wait(6100)
    expect(fetches()).toBe(before + 2)
  })

  it('does not run if nothing is processing', async () => {
    serverHas(makeDocument('ready'))
    await start()
    const before = fetches()
    await wait(9000)
    expect(fetches()).toBe(before)
  })

  it('does not miss what happened before connecting', async () => {
    await start()
    const before = fetches()
    FakeSocket.last.becomeLive()
    await wait(1)
    expect(fetches()).toBe(before + 1)
  })
})
