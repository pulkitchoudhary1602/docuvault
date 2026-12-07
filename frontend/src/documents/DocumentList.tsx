import { useState } from 'react'
import LoadError from '../components/LoadError'
import Pagination from '../components/Pagination'
import Skeleton from '../components/Skeleton'
import { useMediaQuery } from '../lib/useMediaQuery'
import DocumentItem from './DocumentItem'
import { PAGE_SIZE, useDocuments, type DocumentView, type ListedDocument } from './queries'

const EMPTY_MESSAGES: Record<DocumentView, [string, string]> = {
  mine: ['No documents yet', 'Upload your first one: drop a file in the area above.'],
  shared: ['Nothing shared with you yet', 'Documents that others share with you appear here.'],
}

export default function DocumentList({ view }: { view: DocumentView }) {
  const [page, setPage] = useState(0)
  const { data, error, refetch, isFetching, isPlaceholderData } = useDocuments(view, page)

  // After deleting the only document on the last page, go to the new last page.
  const lastPage = Math.max(0, Math.ceil((data?.total ?? 0) / PAGE_SIZE) - 1)
  const isBeyondEnd = data !== undefined && !isPlaceholderData && page > lastPage
  if (isBeyondEnd) setPage(lastPage)

  if (!data && error) {
    return (
      <LoadError
        message="Couldn’t load the documents."
        error={error}
        retrying={isFetching}
        onRetry={() => void refetch()}
      />
    )
  }
  if (!data) return <Skeleton label="Loading documents…" />
  if (data.total === 0) {
    const [title, text] = EMPTY_MESSAGES[view]
    return (
      <div className="py-10 text-center">
        <p className="text-lg font-semibold">{title}</p>
        <p className="text-muted">{text}</p>
      </div>
    )
  }

  return (
    <>
      <Documents items={data.items} view={view} />
      <Pagination
        offset={data.offset}
        count={data.items.length}
        total={data.total}
        onPrevious={page > 0 ? () => setPage(page - 1) : undefined}
        onNext={page < lastPage ? () => setPage(page + 1) : undefined}
      />
    </>
  )
}

function Documents({ items, view }: { items: ListedDocument[]; view: DocumentView }) {
  const isWide = useMediaQuery('(min-width: 64rem)')

  if (!isWide) {
    return (
      <ul className="space-y-3">
        {items.map((item) => (
          <DocumentItem key={item.id} document={item} view={view} layout="card" />
        ))}
      </ul>
    )
  }
  const sharedColumns = view === 'shared' ? ['Owner', 'Access'] : []
  const columns = ['Name', ...sharedColumns, 'Type', 'Size', 'Status', 'Pages', 'Added', 'Actions']
  return (
    <table className="w-full">
      <thead>
        <tr>
          {columns.map((column) => (
            <th key={column} scope="col" className="pr-4 pb-2 text-left font-normal text-muted">
              {column}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {items.map((item) => (
          <DocumentItem key={item.id} document={item} view={view} layout="row" />
        ))}
      </tbody>
    </table>
  )
}
