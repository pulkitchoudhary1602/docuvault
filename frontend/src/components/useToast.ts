import { createContext, useContext } from 'react'

export interface Toasts {
  success: (message: string) => void
  error: (message: string) => void
}

export const ToastContext = createContext<Toasts | null>(null)

/** Sets the element that toasts appear in. Null is for the normal place. */
export const ToastHostContext = createContext<(host: HTMLElement | null) => void>(() => {})

export function useToast(): Toasts {
  const toasts = useContext(ToastContext)
  if (!toasts) throw new Error('useToast must be used inside ToastProvider')
  return toasts
}
