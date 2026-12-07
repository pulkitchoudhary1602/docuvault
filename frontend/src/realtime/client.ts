import { BASE_URL, session } from '../api/client'

export type ConnectionState = 'connecting' | 'live' | 'reconnecting' | 'offline'

const FIRST_DELAY_MS = 1000
export const MAX_DELAY_MS = 30_000
/** A connection that lasts this long counts as stable. */
const STABLE_MS = 10_000
/** How long the server may take to answer. */
const ANSWER_TIMEOUT_MS = 10_000
/** How often to check that the connection still works. A broken one may look open. */
const PING_INTERVAL_MS = 30_000

// The server's close codes
const INVALID_MESSAGE = 4400
const UNAUTHORIZED = 4401
const TOO_MANY_CONNECTIONS = 4429
const TRY_AGAIN_LATER = 1013

interface Handlers {
  onState: (state: ConnectionState) => void
  /** Events may have been missed until now. */
  onLive: (isReconnect: boolean) => void
  onMessage: (message: unknown) => void
  onUnauthorized: () => void
}

function socketUrl(): string {
  const { protocol, host } = window.location
  return `${protocol === 'https:' ? 'wss:' : 'ws:'}//${host}${BASE_URL}/ws/notifications`
}

function canConnect(): boolean {
  return navigator.onLine && document.visibilityState !== 'hidden'
}

/** Keeps a WebSocket to the server open, for as long as the page is visible and online. */
export class NotificationClient {
  private readonly handlers: Handlers
  private socket: WebSocket | null = null
  private running = false
  private isLive = false
  private wasLive = false
  private failures = 0
  /** Don't connect before this time. */
  private notBefore = 0
  private connectTimer: number | undefined
  private stableTimer: number | undefined
  private pingTimer: number | undefined
  private answerTimer: number | undefined

  constructor(handlers: Handlers) {
    this.handlers = handlers
  }

  start() {
    this.running = true
    document.addEventListener('visibilitychange', this.update)
    window.addEventListener('online', this.update)
    window.addEventListener('offline', this.update)
    this.update()
  }

  stop() {
    this.running = false
    document.removeEventListener('visibilitychange', this.update)
    window.removeEventListener('online', this.update)
    window.removeEventListener('offline', this.update)
    this.disconnect()
  }

  /** Connects or disconnects, depending on the page and the browser. */
  private readonly update = () => {
    if (!canConnect()) {
      this.disconnect()
      this.handlers.onState(navigator.onLine ? this.connectingState() : 'offline')
    } else if (!this.socket) {
      this.handlers.onState(this.connectingState())
      // Never right now: in development, React starts, stops and starts again.
      this.connectIn(Math.max(0, this.notBefore - Date.now()))
    }
  }

  private connectingState(): ConnectionState {
    return this.wasLive || this.failures > 0 ? 'reconnecting' : 'connecting'
  }

  private connectIn(ms: number) {
    window.clearTimeout(this.connectTimer)
    this.connectTimer = window.setTimeout(() => this.connect(), ms)
  }

  private connect() {
    const token = session.getToken()
    if (!token) {
      this.handlers.onState('offline')
      return
    }
    const socket = new WebSocket(socketUrl())
    this.socket = socket
    this.expectAnswer()
    // After disconnect(), this.socket is another one or null, and these do nothing.
    socket.onopen = () => {
      if (socket === this.socket) socket.send(JSON.stringify({ type: 'auth', token }))
    }
    socket.onmessage = ({ data }) => {
      if (socket === this.socket) this.handleMessage(data)
    }
    socket.onclose = ({ code }) => {
      if (socket === this.socket) this.handleClose(code)
    }
  }

  private disconnect() {
    window.clearTimeout(this.connectTimer)
    window.clearTimeout(this.stableTimer)
    window.clearTimeout(this.answerTimer)
    window.clearInterval(this.pingTimer)
    const socket = this.socket
    this.socket = null
    this.isLive = false
    socket?.close()
  }

  private handleMessage(data: unknown) {
    const message = parseObject(data)
    if (!message) return
    if (this.isLive) {
      window.clearTimeout(this.answerTimer) // any message shows that the connection works
      this.handlers.onMessage(message)
    } else if (message.type === 'ready') {
      window.clearTimeout(this.answerTimer)
      this.becomeLive()
    }
  }

  private becomeLive() {
    const isReconnect = this.wasLive
    this.isLive = true
    this.wasLive = true
    this.stableTimer = window.setTimeout(() => {
      this.failures = 0
    }, STABLE_MS)
    this.pingTimer = window.setInterval(() => {
      this.socket?.send(JSON.stringify({ type: 'ping' }))
      this.expectAnswer()
    }, PING_INTERVAL_MS)
    this.handlers.onState('live')
    this.handlers.onLive(isReconnect)
  }

  private expectAnswer() {
    window.clearTimeout(this.answerTimer)
    this.answerTimer = window.setTimeout(() => this.retry(), ANSWER_TIMEOUT_MS)
  }

  private handleClose(code: number) {
    if (code === UNAUTHORIZED) {
      this.stop()
      this.handlers.onState('offline')
      this.handlers.onUnauthorized()
    } else if (code === INVALID_MESSAGE) {
      this.stop() // it would only happen again
      this.handlers.onState('offline')
    } else {
      this.retry(code === TOO_MANY_CONNECTIONS || code === TRY_AGAIN_LATER)
    }
  }

  private retry(longWait = false) {
    this.disconnect()
    if (!this.running) return
    const step = Math.min(MAX_DELAY_MS, FIRST_DELAY_MS * 2 ** this.failures)
    // Random, so that after an outage not all browsers come back at the same moment.
    const delay = longWait
      ? MAX_DELAY_MS * (1 + Math.random() / 2)
      : step * (0.5 + Math.random() / 2)
    this.failures += 1
    // After a long wait was asked for, coming back to the page doesn't shorten it.
    if (longWait) this.notBefore = Date.now() + delay
    this.handlers.onState('reconnecting')
    this.connectIn(delay)
  }
}

function parseObject(data: unknown): Record<string, unknown> | null {
  if (typeof data !== 'string') return null
  try {
    const value: unknown = JSON.parse(data)
    return typeof value === 'object' && value !== null ? { ...value } : null
  } catch {
    return null
  }
}
