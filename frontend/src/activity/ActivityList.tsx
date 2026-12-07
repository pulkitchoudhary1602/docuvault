import type { ActivityEvent } from '../api/types'
import { useAuth } from '../auth/useAuth'
import { formatFullDate, formatRelativeTime } from '../lib/format'
import { describeEvent } from './sentences'

export default function ActivityList({ events }: { events: ActivityEvent[] }) {
  const { user } = useAuth()

  return (
    <ul aria-label="Activity">
      {events.map((event) => (
        <li
          key={event.id}
          className="flex flex-wrap items-baseline justify-between gap-x-4 border-t border-tab py-3 first:border-t-0"
        >
          <span className="min-w-48 flex-1 wrap-anywhere">
            {describeEvent(event, user?.email)}
          </span>
          <time
            dateTime={event.created_at}
            title={formatFullDate(event.created_at)}
            className="text-sm whitespace-nowrap text-muted"
          >
            {formatRelativeTime(event.created_at)}
          </time>
        </li>
      ))}
    </ul>
  )
}
