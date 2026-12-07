import type { ConnectionState } from './client'
import { useConnectionState } from './useConnectionState'

const LOOKS: Record<ConnectionState, { label: string; color: string }> = {
  connecting: { label: 'Connecting', color: 'bg-amber-500' },
  live: { label: 'Live', color: 'bg-green-600' },
  reconnecting: { label: 'Reconnecting', color: 'bg-amber-500' },
  offline: { label: 'Offline', color: 'bg-edge' },
}

export default function ConnectionIndicator() {
  const { label, color } = LOOKS[useConnectionState()]
  return (
    <span title={label} className="shrink-0">
      <span aria-hidden="true" className={`block size-2.5 rounded-full ${color}`} />
      <span className="sr-only">{label}</span>
    </span>
  )
}
