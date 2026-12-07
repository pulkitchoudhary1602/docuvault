import { useId, useLayoutEffect, useRef } from 'react'

interface Props {
  title: string
  message: string
  confirmLabel: string
  pendingLabel: string
  pending: boolean
  onConfirm: () => void
  onCancel: () => void
}

export default function ConfirmDialog(props: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const id = useId()

  // showModal keeps the focus inside, and close gives it back to where it was.
  useLayoutEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  return (
    <dialog
      ref={ref}
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-message`}
      className="m-auto w-full max-w-md rounded-lg bg-white p-6 text-left text-ink backdrop:bg-ink/50"
      // The Escape key
      onCancel={(event) => {
        event.preventDefault()
        if (!props.pending) props.onCancel()
      }}
    >
      <h2 id={`${id}-title`} className="mb-2 text-lg font-bold break-words">
        {props.title}
      </h2>
      <p id={`${id}-message`} className="mb-6">
        {props.message}
      </p>
      <div className="flex justify-end gap-3">
        <button
          type="button"
          className="button-quiet"
          disabled={props.pending}
          onClick={props.onCancel}
        >
          Cancel
        </button>
        <button
          type="button"
          className="button-danger"
          disabled={props.pending}
          onClick={props.onConfirm}
        >
          {props.pending ? props.pendingLabel : props.confirmLabel}
        </button>
      </div>
    </dialog>
  )
}
