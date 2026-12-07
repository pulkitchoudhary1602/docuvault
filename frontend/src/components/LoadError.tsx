import { errorText } from '../lib/errors'

interface Props {
  message: string
  error: unknown
  retrying: boolean
  onRetry: () => void
}

export default function LoadError({ message, error, retrying, onRetry }: Props) {
  return (
    <div className="py-10 text-center">
      <p role="alert" className="mb-4">
        {message} {errorText(error)}
      </p>
      <button type="button" className="button-quiet" disabled={retrying} onClick={onRetry}>
        Retry
      </button>
    </div>
  )
}
