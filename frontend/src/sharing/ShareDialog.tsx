import { useId, useRef } from 'react'
import type { Share } from '../api/types'
import LoadError from '../components/LoadError'
import Modal from '../components/Modal'
import Skeleton from '../components/Skeleton'
import type { ListedDocument } from '../documents/queries'
import { shareErrorText } from './errors'
import GeneralAccess from './GeneralAccess'
import PermissionSelect from './PermissionSelect'
import { useChangeShare, useRemoveShare, useShares } from './queries'
import ShareForm from './ShareForm'

interface Props {
  document: ListedDocument
  onClose: () => void
}

export default function ShareDialog({ document, onClose }: Props) {
  const id = useId()
  const listHeading = useRef<HTMLHeadingElement>(null)
  const { data: shares } = useShares(document.id)

  return (
    <Modal labelledBy={`${id}-title`} onClose={onClose}>
      <h2 id={`${id}-title`} className="mb-4 text-lg font-bold wrap-anywhere">
        Share {document.filename}
      </h2>
      <ShareForm document={document} shares={shares} />
      {document.access === 'owner' && <GeneralAccess documentId={document.id} />}
      <h3 ref={listHeading} tabIndex={-1} className="mt-6 mb-2 font-bold">
        Who has access
      </h3>
      <ShareList
        document={document}
        // Otherwise the focus would be lost with the button.
        onRemoved={() => listHeading.current?.focus()}
      />
      <div className="mt-6 flex justify-end">
        <button type="button" className="button-quiet" onClick={onClose}>
          Close
        </button>
      </div>
    </Modal>
  )
}

interface ShareListProps {
  document: ListedDocument
  onRemoved: () => void
}

function ShareList({ document, onRemoved }: ShareListProps) {
  const { data: shares, error, isFetching, refetch } = useShares(document.id)

  if (!shares && error) {
    return (
      <LoadError
        message="Couldn’t load who has access."
        error={new Error(shareErrorText(error))}
        retrying={isFetching}
        onRetry={() => void refetch()}
      />
    )
  }
  if (!shares) return <Skeleton label="Loading who has access…" />
  if (shares.length === 0) return <p className="text-muted">Only you, so far.</p>
  return (
    <ul>
      {shares.map((share) => (
        <ShareRow key={share.user_id} document={document} share={share} onRemoved={onRemoved} />
      ))}
    </ul>
  )
}

interface ShareRowProps extends ShareListProps {
  share: Share
}

function ShareRow({ document, share, onRemoved }: ShareRowProps) {
  const { email } = share
  const change = useChangeShare(document, share)
  const remove = useRemoveShare(document, share, onRemoved)
  const pending = change.isPending || remove.isPending

  return (
    <li className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-tab py-2">
      <span className="min-w-40 flex-1 wrap-anywhere">{email}</span>
      <PermissionSelect
        aria-label={`Permission for ${email}`}
        className="py-1"
        value={change.isPending ? change.variables : share.permission}
        // Not disabled, because that would lose the focus.
        aria-disabled={pending}
        onChange={(permission) => {
          if (!pending) change.mutate(permission)
        }}
      />
      <button
        type="button"
        className="button-link"
        aria-label={`Remove ${email}`}
        disabled={pending}
        onClick={() => remove.mutate()}
      >
        Remove
      </button>
    </li>
  )
}
