import { useId } from 'react'
import Modal from './Modal'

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
  const id = useId()

  return (
    <Modal
      labelledBy={`${id}-title`}
      describedBy={`${id}-message`}
      onClose={() => {
        if (!props.pending) props.onCancel()
      }}
    >
      <h2 id={`${id}-title`} className="mb-2 text-lg font-bold break-words">
        {props.title}
      </h2>
      <p id={`${id}-message`} className="mb-6 break-words">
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
    </Modal>
  )
}
