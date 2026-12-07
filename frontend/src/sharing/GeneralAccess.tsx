import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import type { DocumentLink } from '../api/types'
import LoadError from '../components/LoadError'
import { useToast } from '../components/useToast'
import { shareErrorText } from './errors'
import { useChangeLink, useLink, type LinkAction } from './linkQueries'

/** The part of the share dialog about "anyone with the link". Only for the owner. */
export default function GeneralAccess({ documentId }: { documentId: string }) {
  const id = useId()
  const { data: link, error, isFetching, refetch } = useLink(documentId)

  return (
    <section aria-labelledby={`${id}-title`} className="mt-6">
      <h3 id={`${id}-title`} className="mb-2 font-bold">
        General access
      </h3>
      {link ? (
        <LinkSettings documentId={documentId} link={link} titleId={`${id}-title`} />
      ) : error ? (
        <LoadError
          message="Couldn’t load the link."
          error={new Error(shareErrorText(error))}
          retrying={isFetching}
          onRetry={() => void refetch()}
        />
      ) : (
        <p role="status" className="text-muted">
          Loading the link…
        </p>
      )}
    </section>
  )
}

interface LinkSettingsProps {
  documentId: string
  link: DocumentLink
  titleId: string
}

function LinkSettings({ documentId, link, titleId }: LinkSettingsProps) {
  const select = useRef<HTMLSelectElement>(null)
  const newLinkButton = useRef<HTMLButtonElement>(null)
  const [asking, setAsking] = useState<'regenerate' | 'disable' | null>(null)
  const { mutate, isPending, variables } = useChangeLink(documentId)

  // Disabling a control or removing it loses the focus. Give it back when we're done.
  useEffect(() => {
    if (!isPending) return
    const element = select.current
    return () => {
      if (document.activeElement === document.body) element?.focus()
    }
  }, [isPending])

  // The link may have been turned off elsewhere while we were asking.
  const confirming = link.enabled ? asking : null
  // Show the choice already while asking or waiting.
  const running: LinkAction | null = isPending ? variables : null
  const isOn = running ? running !== 'disable' : link.enabled && confirming !== 'disable'

  function run(action: LinkAction) {
    setAsking(null)
    mutate(action)
  }

  function cancel() {
    setAsking(null)
    const origin = confirming === 'disable' ? select : newLinkButton
    origin.current?.focus()
  }

  return (
    <div className="space-y-3" aria-busy={isPending}>
      <select
        ref={select}
        aria-labelledby={titleId}
        className="w-full rounded border border-edge bg-white px-2 py-2.5"
        value={isOn ? 'anyone' : 'restricted'}
        disabled={isPending}
        onChange={(event) => {
          if (event.target.value === 'anyone') {
            setAsking(null)
            if (!link.enabled) mutate('enable')
          } else {
            setAsking('disable')
          }
        }}
      >
        <option value="restricted">Restricted: only people you added</option>
        <option value="anyone">Anyone with the link: view and download</option>
      </select>

      {link.enabled && link.token && (
        <LinkField url={`${window.location.origin}/s/${link.token}`} disabled={isPending}>
          <button
            ref={newLinkButton}
            type="button"
            className="button-quiet"
            disabled={isPending}
            onClick={() => setAsking('regenerate')}
          >
            Create new link
          </button>
        </LinkField>
      )}

      {confirming === 'regenerate' && (
        <Confirmation
          message="Create a new link? The old link stops working immediately."
          confirmLabel="Create"
          onConfirm={() => run('regenerate')}
          onCancel={cancel}
        />
      )}
      {confirming === 'disable' && (
        <Confirmation
          message="Turn off the link? It stops working immediately."
          confirmLabel="Turn off"
          onConfirm={() => run('disable')}
          onCancel={cancel}
        />
      )}
    </div>
  )
}

interface LinkFieldProps {
  url: string
  disabled: boolean
  children: ReactNode
}

function LinkField({ url, disabled, children }: LinkFieldProps) {
  const input = useRef<HTMLInputElement>(null)
  const toast = useToast()

  async function copy() {
    try {
      // Only exists on https and localhost.
      await navigator.clipboard.writeText(url)
      toast.success('Copied')
    } catch {
      input.current?.focus()
      input.current?.select()
      toast.error('Couldn’t copy the link. It’s selected now, so you can copy it yourself.')
    }
  }

  return (
    <>
      <input
        ref={input}
        aria-label="Link"
        className="w-full rounded border border-edge bg-desk px-3 py-2"
        readOnly
        value={url}
        onFocus={(event) => event.target.select()}
      />
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          className="button-quiet"
          disabled={disabled}
          onClick={() => void copy()}
        >
          Copy link
        </button>
        {children}
      </div>
    </>
  )
}

interface ConfirmationProps {
  message: string
  confirmLabel: string
  onConfirm: () => void
  onCancel: () => void
}

/** Not a ConfirmDialog, because we're inside a dialog already. */
function Confirmation({ message, confirmLabel, onConfirm, onCancel }: ConfirmationProps) {
  const id = useId()
  const cancelButton = useRef<HTMLButtonElement>(null)
  useEffect(() => cancelButton.current?.focus(), [])

  return (
    <div role="group" aria-labelledby={id} className="rounded bg-danger-soft p-3">
      <p id={id} className="mb-3">
        {message}
      </p>
      <div className="flex justify-end gap-3">
        <button ref={cancelButton} type="button" className="button-quiet" onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="button-danger" onClick={onConfirm}>
          {confirmLabel}
        </button>
      </div>
    </div>
  )
}
