import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, vi } from 'vitest'

// jsdom doesn't have these.
window.matchMedia = (query) =>
  ({
    matches: true, // wide screen
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  }) as unknown as MediaQueryList
Element.prototype.scrollIntoView = () => {}
// Like in a browser: the focus moves into a dialog and back, and Escape cancels it.
const focusedBefore = new WeakMap<HTMLDialogElement, Element | null>()
function cancelOnEscape(this: HTMLDialogElement, event: KeyboardEvent) {
  if (event.key === 'Escape') this.dispatchEvent(new Event('cancel', { cancelable: true }))
}
HTMLDialogElement.prototype.showModal = function () {
  focusedBefore.set(this, document.activeElement)
  this.open = true
  this.addEventListener('keydown', cancelOnEscape)
  this.querySelector<HTMLElement>('input, select, button')?.focus()
}
HTMLDialogElement.prototype.close = function () {
  this.open = false
  this.removeEventListener('keydown', cancelOnEscape)
  const element = focusedBefore.get(this)
  if (element instanceof HTMLElement) element.focus()
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  sessionStorage.clear()
})
