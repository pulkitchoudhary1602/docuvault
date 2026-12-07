import { useContext, useLayoutEffect, useRef, type ReactNode } from 'react'
import { ToastHostContext } from './useToast'

interface Props {
  labelledBy: string
  describedBy?: string
  onClose: () => void
  children: ReactNode
}

export default function Modal({ labelledBy, describedBy, onClose, children }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const setToastHost = useContext(ToastHostContext)

  // showModal keeps the focus inside, and close gives it back to where it was.
  useLayoutEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    // Everything outside the dialog is behind it and can't be used, so toasts go inside.
    setToastHost(dialog)
    return () => {
      setToastHost(null)
      dialog?.close()
    }
  }, [setToastHost])

  return (
    <dialog
      ref={ref}
      aria-modal="true"
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      className="m-auto w-full max-w-md rounded-lg bg-white p-6 text-left whitespace-normal text-ink backdrop:bg-ink/50"
      // The Escape key
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
    >
      {children}
    </dialog>
  )
}
