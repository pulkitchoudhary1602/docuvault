import { Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import ActivityFilterBar from '../activity/ActivityFilterBar'
import ActivityList from '../activity/ActivityList'
import {
  ACTIVITY_PAGE_SIZE,
  activityUrl,
  readFilters,
  toQuery,
  type ActivityFilters,
} from '../activity/filters'
import { useActivity } from '../activity/queries'
import LoadError from '../components/LoadError'
import Pagination from '../components/Pagination'
import Skeleton from '../components/Skeleton'

export default function ActivityPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const filters = readFilters(params)
  const { data, error, isFetching, isPlaceholderData, refetch } = useActivity(toQuery(filters))

  function changeFilters(changes: Partial<ActivityFilters>) {
    void navigate(activityUrl({ ...filters, ...changes, page: 1 }), { replace: true })
  }

  function content() {
    if (!data && error) {
      return (
        <LoadError
          message="Couldn’t load the activity."
          error={error}
          retrying={isFetching}
          onRetry={() => void refetch()}
        />
      )
    }
    if (!data) return <Skeleton label="Loading activity…" />
    if (data.total === 0) {
      const isFiltered = activityUrl({ ...filters, page: 1 }) !== activityUrl({})
      return isFiltered ? (
        <div className="py-10 text-center">
          <p className="mb-4 text-lg font-semibold">No activity matches these filters</p>
          <button
            type="button"
            className="button-quiet"
            onClick={() => void navigate(activityUrl({}))}
          >
            Clear filters
          </button>
        </div>
      ) : (
        <div className="py-10 text-center">
          <p className="text-lg font-semibold">No activity yet</p>
          <p className="text-muted">What happens to your documents appears here.</p>
        </div>
      )
    }
    const lastPage = Math.ceil(data.total / ACTIVITY_PAGE_SIZE)
    if (!isPlaceholderData && filters.page > lastPage) {
      return <Navigate replace to={activityUrl({ ...filters, page: lastPage })} />
    }
    const goTo = (page: number) => () => void navigate(activityUrl({ ...filters, page }))
    return (
      <div className="rounded-lg border border-edge bg-white px-4 py-1 sm:px-6">
        <ActivityList events={data.items} />
        <div className="pb-4">
          <Pagination
            offset={data.offset}
            count={data.items.length}
            total={data.total}
            noun="event"
            onPrevious={filters.page > 1 ? goTo(filters.page - 1) : undefined}
            onNext={filters.page < lastPage ? goTo(filters.page + 1) : undefined}
          />
        </div>
      </div>
    )
  }

  return (
    <>
      <h1 className="mb-4 text-2xl font-bold">Activity</h1>
      <ActivityFilterBar filters={filters} events={data?.items ?? []} onChange={changeFilters} />
      <div aria-busy={isFetching}>{content()}</div>
    </>
  )
}
