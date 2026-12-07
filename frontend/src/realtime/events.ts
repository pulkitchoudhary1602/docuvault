import type { QueryClient } from '@tanstack/react-query'
import type { DocumentStatus, Permission } from '../api/types'
import type { Toasts } from '../components/useToast'
import type { DocumentPage, ListedDocument } from '../documents/queries'

interface DocumentInfo {
  document_id: string
  filename: string
}

type NotificationEvent =
  | {
      type: 'document.processed'
      data: DocumentInfo & {
        status: DocumentStatus
        page_count: number | null
        error_message: string | null
      }
    }
  | {
      type: 'document.shared' // also when the permission changes
      data: DocumentInfo & { permission: Permission; shared_by: string }
    }
  // For a renamed one, filename is the new name.
  | { type: 'document.renamed' | 'document.deleted' | 'document.share_revoked'; data: DocumentInfo }

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/** Returns null for anything that we don't know or that isn't as expected. */
export function parseEvent(message: unknown): NotificationEvent | null {
  if (!isObject(message) || !isObject(message.data)) return null
  const { type, data } = message
  const { document_id, filename } = data
  if (typeof document_id !== 'string' || typeof filename !== 'string') return null

  if (type === 'document.processed') {
    const { status, page_count, error_message } = data
    if (status !== 'ready' && status !== 'failed' && status !== 'processing') return null
    return {
      type,
      data: {
        document_id,
        filename,
        status,
        page_count: typeof page_count === 'number' ? page_count : null,
        error_message: typeof error_message === 'string' ? error_message : null,
      },
    }
  }
  if (type === 'document.shared') {
    const { permission, shared_by } = data
    if (permission !== 'view' && permission !== 'edit') return null
    if (typeof shared_by !== 'string') return null
    return { type, data: { document_id, filename, permission, shared_by } }
  }
  if (
    type === 'document.renamed' ||
    type === 'document.deleted' ||
    type === 'document.share_revoked'
  ) {
    return { type, data: { document_id, filename } }
  }
  return null
}

/** Reload everything that depends on the documents. */
export function refetchAll(queryClient: QueryClient) {
  for (const key of ['documents', 'shares', 'search', 'activity']) {
    void queryClient.invalidateQueries({ queryKey: [key] })
  }
}

/** Change a document in the lists right away, before they are reloaded. */
function updateDocument(queryClient: QueryClient, id: string, changes: Partial<ListedDocument>) {
  queryClient.setQueriesData<DocumentPage>(
    { queryKey: ['documents'] },
    (page) =>
      page && {
        ...page,
        items: page.items.map((item) => (item.id === id ? { ...item, ...changes } : item)),
      },
  )
}

function removeDocument(queryClient: QueryClient, id: string) {
  queryClient.setQueriesData<DocumentPage>({ queryKey: ['documents'] }, (page) => {
    if (!page?.items.some((item) => item.id === id)) return page
    return {
      ...page,
      items: page.items.filter((item) => item.id !== id),
      total: page.total - 1,
    }
  })
}

export function handleEvent(event: NotificationEvent, queryClient: QueryClient, toast: Toasts) {
  const { document_id: id, filename } = event.data

  if (event.type === 'document.processed') {
    const { status, page_count, error_message } = event.data
    updateDocument(queryClient, id, { status, page_count, error_message })
    if (status === 'ready') toast.success(`${filename} is ready`)
    if (status === 'failed') toast.error(`${filename} couldn’t be processed`)
  }

  if (event.type === 'document.renamed') updateDocument(queryClient, id, { filename })

  if (event.type === 'document.deleted' || event.type === 'document.share_revoked') {
    removeDocument(queryClient, id)
  }

  if (event.type === 'document.shared') {
    const { permission, shared_by } = event.data
    const pages = queryClient.getQueriesData<DocumentPage>({ queryKey: ['documents', 'shared'] })
    const isKnown = pages.some(([, page]) => page?.items.some((item) => item.id === id))
    toast.success(
      isKnown
        ? `You can now ${permission} ${filename}`
        : `${shared_by} shared ${filename} with you`,
    )
  }

  refetchAll(queryClient)
}
