import { useRef, useState, type ReactNode } from 'react'
import ActivityDialog from '../activity/ActivityDialog'
import ConfirmDialog from '../components/ConfirmDialog'
import { canView, fileTypeName } from '../lib/files'
import { formatBytes, formatFullDate, formatRelativeTime } from '../lib/format'
import { useLeaveDocument } from '../sharing/queries'
import ShareDialog from '../sharing/ShareDialog'
import { AccessBadge, StatusBadge } from './badges'
import {
  useDeleteDocument,
  useDownloadDocument,
  useRenameDocument,
  useViewDocument,
  type DocumentView,
  type ListedDocument,
} from './queries'
import RenameForm from './RenameForm'

interface Props {
  document: ListedDocument
  view: DocumentView
  /** A table row on wide screens, a card on narrow ones. */
  layout: 'row' | 'card'
}

export default function DocumentItem({ document, view, layout }: Props) {
  const { name, actions } = useNameAndActions(document)
  const size = formatBytes(document.size_bytes)
  const type = fileTypeName(document.filename)
  const status = <StatusBadge status={document.status} error_message={document.error_message} />
  const created = (
    <time dateTime={document.created_at} title={formatFullDate(document.created_at)}>
      {formatRelativeTime(document.created_at)}
    </time>
  )

  if (layout === 'row') {
    return (
      <tr className="border-t border-tab align-top">
        <th scope="row" className="py-3 pr-4 text-left font-semibold wrap-anywhere">
          {name}
        </th>
        {view === 'shared' && (
          <>
            <td className="py-3 pr-4 wrap-anywhere">{document.owner_email}</td>
            <td className="py-3 pr-4">
              <AccessBadge access={document.access} />
            </td>
          </>
        )}
        <td className="py-3 pr-4">{type}</td>
        <td className="py-3 pr-4 whitespace-nowrap">{size}</td>
        <td className="py-3 pr-4">{status}</td>
        <td className="py-3 pr-4">{document.page_count ?? '–'}</td>
        <td className="py-3 pr-4 whitespace-nowrap">{created}</td>
        <td className="py-3 whitespace-nowrap">{actions}</td>
      </tr>
    )
  }
  return (
    <li className="space-y-2 rounded-lg border border-edge p-4">
      <div className="font-semibold wrap-anywhere">{name}</div>
      {view === 'shared' && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="wrap-anywhere">From {document.owner_email}</span>
          <AccessBadge access={document.access} />
        </div>
      )}
      <div className="flex flex-wrap gap-x-4 text-muted">
        <span>{type}</span>
        <span>{size}</span>
        {document.page_count !== null && (
          <span>
            {document.page_count} {document.page_count === 1 ? 'page' : 'pages'}
          </span>
        )}
        {created}
      </div>
      <div>{status}</div>
      <div>{actions}</div>
    </li>
  )
}

/** The two parts that belong together: "Rename" in the actions changes the name. */
function useNameAndActions(document: ListedDocument): { name: ReactNode; actions: ReactNode } {
  const [renaming, setRenaming] = useState(false)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const [sharing, setSharing] = useState(false)
  const [showingActivity, setShowingActivity] = useState(false)
  const [confirmingLeave, setConfirmingLeave] = useState(false)
  const renameButton = useRef<HTMLButtonElement>(null)
  const download = useDownloadDocument()
  const viewFile = useViewDocument()
  const rename = useRenameDocument()
  const remove = useDeleteDocument()
  const leave = useLeaveDocument(document)
  const { id, filename, access, owner_email } = document

  function stopRenaming() {
    setRenaming(false)
    renameButton.current?.focus() // or the focus would be lost with the input
  }

  const name = renaming ? (
    <RenameForm
      filename={filename}
      onSave={(newName) => {
        stopRenaming()
        rename.mutate({ id, filename: newName })
      }}
      onCancel={stopRenaming}
    />
  ) : (
    filename
  )

  const actions = (
    <div className="flex flex-wrap gap-x-2 gap-y-1">
      {canView(document.content_type) && (
        <button
          type="button"
          className="button-link"
          aria-label={`View ${filename}`}
          disabled={viewFile.isPending}
          onClick={() => viewFile.mutate(document)}
        >
          View
        </button>
      )}
      <button
        type="button"
        className="button-link"
        aria-label={`Download ${filename}`}
        disabled={download.isPending}
        onClick={() => download.mutate(document)}
      >
        Download
      </button>
      {access === 'owner' && (
        <button
          type="button"
          className="button-link"
          aria-label={`Share ${filename}`}
          onClick={() => setSharing(true)}
        >
          Share
        </button>
      )}
      {access !== 'view' && (
        <button
          ref={renameButton}
          type="button"
          className="button-link"
          aria-label={`Rename ${filename}`}
          onClick={() => setRenaming(true)}
        >
          Rename
        </button>
      )}
      {access === 'owner' && (
        <button
          type="button"
          className="button-link"
          aria-label={`Activity of ${filename}`}
          onClick={() => setShowingActivity(true)}
        >
          Activity
        </button>
      )}
      {access === 'owner' && (
        <button
          type="button"
          className="button-link"
          aria-label={`Delete ${filename}`}
          onClick={() => setConfirmingDelete(true)}
        >
          Delete
        </button>
      )}
      {access !== 'owner' && (
        <button
          type="button"
          className="button-link"
          aria-label={`Leave ${filename}`}
          onClick={() => setConfirmingLeave(true)}
        >
          Leave
        </button>
      )}
      {sharing && <ShareDialog document={document} onClose={() => setSharing(false)} />}
      {showingActivity && (
        <ActivityDialog document={document} onClose={() => setShowingActivity(false)} />
      )}
      {confirmingLeave && (
        <ConfirmDialog
          title={`Leave ${filename}?`}
          message={`You’ll lose access, until ${owner_email ?? 'the owner'} shares it with you again.`}
          confirmLabel="Leave"
          pendingLabel="Leaving…"
          pending={leave.isPending}
          onConfirm={() =>
            leave.mutate(undefined, { onSettled: () => setConfirmingLeave(false) })
          }
          onCancel={() => setConfirmingLeave(false)}
        />
      )}
      {confirmingDelete && (
        <ConfirmDialog
          title={`Delete ${filename}?`}
          message="This can’t be undone. Anyone it’s shared with loses access too."
          confirmLabel="Delete"
          pendingLabel="Deleting…"
          pending={remove.isPending}
          onConfirm={() =>
            remove.mutate(document, { onSettled: () => setConfirmingDelete(false) })
          }
          onCancel={() => setConfirmingDelete(false)}
        />
      )}
    </div>
  )
  return { name, actions }
}
