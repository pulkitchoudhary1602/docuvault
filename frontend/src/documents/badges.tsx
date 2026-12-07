import type { Access, DocumentRead } from '../api/types'

const badge = 'inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-sm font-semibold'

type StatusProps = Pick<DocumentRead, 'status' | 'error_message'>

export function StatusBadge({ status, error_message }: StatusProps) {
  if (status === 'processing') {
    return (
      <span className={`${badge} bg-amber-100 text-amber-900`}>
        <span
          aria-hidden="true"
          data-testid="spinner"
          className="size-3 animate-spin rounded-full border-2 border-amber-900 border-t-transparent motion-reduce:animate-none"
        />
        Processing
      </span>
    )
  }
  if (status === 'ready') {
    return <span className={`${badge} bg-green-100 text-green-900`}>Ready</span>
  }
  const failed = <span className={`${badge} bg-red-100 text-red-900`}>Failed</span>
  if (!error_message) return failed
  return (
    <details>
      <summary className="cursor-pointer rounded" title={error_message}>
        {failed}
      </summary>
      <p className="mt-1 text-sm break-words text-danger">{error_message}</p>
    </details>
  )
}

const ACCESS_LABELS: Record<Access, string> = {
  owner: 'Owner',
  edit: 'Can edit',
  view: 'Can view',
}

export function AccessBadge({ access }: { access: Access }) {
  return <span className={`${badge} bg-desk whitespace-nowrap`}>{ACCESS_LABELS[access]}</span>
}
