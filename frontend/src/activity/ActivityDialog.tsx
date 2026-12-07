import { useId } from 'react'
import { Link } from 'react-router-dom'
import LoadError from '../components/LoadError'
import Modal from '../components/Modal'
import Skeleton from '../components/Skeleton'
import type { ListedDocument } from '../documents/queries'
import ActivityList from './ActivityList'
import { activityUrl } from './filters'
import { useDocumentActivity } from './queries'

interface Props {
  document: ListedDocument
  onClose: () => void
}

/** The latest activity of one document. */
export default function ActivityDialog({ document, onClose }: Props) {
  const id = useId()
  return (
    <Modal labelledBy={`${id}-title`} onClose={onClose}>
      <h2 id={`${id}-title`} className="mb-4 text-lg font-bold wrap-anywhere">
        Activity for {document.filename}
      </h2>
      <LatestActivity documentId={document.id} />
      <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
        <Link to={activityUrl({ document: document.id })} className="button-link">
          View all activity
        </Link>
        <button type="button" className="button-quiet" onClick={onClose}>
          Close
        </button>
      </div>
    </Modal>
  )
}

function LatestActivity({ documentId }: { documentId: string }) {
  const { data, error, isFetching, refetch } = useDocumentActivity(documentId)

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
  if (data.items.length === 0) return <p className="text-muted">No activity yet</p>
  return <ActivityList events={data.items} />
}
