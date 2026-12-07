import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { ToastContext, ToastHostContext, type Toasts } from './useToast'

const DISMISS_AFTER_MS = 5000

interface ToastData {
  id: number
  kind: 'success' | 'error'
  message: string
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastData[]>([])
  const [host, setHost] = useState<HTMLElement | null>(null)
  const nextId = useRef(1)

  const dismiss = useCallback((id: number) => {
    setItems((current) => current.filter((item) => item.id !== id))
  }, [])

  const toasts = useMemo<Toasts>(() => {
    const add = (kind: ToastData['kind'], message: string) => {
      const id = nextId.current++
      setItems((current) => [...current, { id, kind, message }])
    }
    return {
      success: (message) => add('success', message),
      error: (message) => add('error', message),
    }
  }, [])

  // Always there, because screen readers only notice changes inside it.
  const list = (
    <div
      aria-live="polite"
      className="pointer-events-none fixed inset-x-4 bottom-4 z-10 flex flex-col items-end gap-2"
    >
      {items.map((item) => (
        <ToastItem key={item.id} toast={item} onDismiss={dismiss} />
      ))}
    </div>
  )

  return (
    <ToastContext value={toasts}>
      <ToastHostContext value={setHost}>{children}</ToastHostContext>
      {host ? createPortal(list, host) : list}
    </ToastContext>
  )
}

interface ToastItemProps {
  toast: ToastData
  onDismiss: (id: number) => void
}

function ToastItem({ toast, onDismiss }: ToastItemProps) {
  useEffect(() => {
    const timer = setTimeout(() => onDismiss(toast.id), DISMISS_AFTER_MS)
    return () => clearTimeout(timer)
  }, [toast.id, onDismiss])

  return (
    <div
      className={`pointer-events-auto flex max-w-sm items-start gap-3 rounded px-4 py-3 text-white shadow-lg ${
        toast.kind === 'error' ? 'bg-danger' : 'bg-ink'
      }`}
    >
      <p className="min-w-0 break-words">{toast.message}</p>
      <button
        type="button"
        aria-label="Dismiss message"
        className="shrink-0 cursor-pointer rounded px-1 outline-white hover:bg-white/20"
        onClick={() => onDismiss(toast.id)}
      >
        ✕
      </button>
    </div>
  )
}
