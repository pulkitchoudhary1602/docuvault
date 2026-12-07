import { createContext, useContext } from 'react'

export interface Toasts {
  success: (message: string) => void
  error: (message: string) => void
}

export const ToastContext = createContext<Toasts | null>(null)

export function useToast(): Toasts {
  const toasts = useContext(ToastContext)
  if (!toasts) throw new Error('useToast must be used inside ToastProvider')
  return toasts
}
