import type { QueryClient } from '@tanstack/react-query'
import type { DocumentStatus, Permission } from '../api/types'
import type { Toasts } from '../components/useToast'
import type { DocumentPage } from '../documents/queries'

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
  | { type: 'document.share_revoked'; data: DocumentInfo }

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
  if (type === 'document.share_revoked') return { type, data: { document_id, filename } }
  return null
}

/** Reload the documents, the shares and the search results. */
export function refetchAll(queryClient: QueryClient) {
  for (const key of ['documents', 'shares', 'search']) {
    void queryClient.invalidateQueries({ queryKey: [key] })
  }
}

export function handleEvent(event: NotificationEvent, queryClient: QueryClient, toast: Toasts) {
  const { document_id: id, filename } = event.data

  if (event.type === 'document.processed') {
    const { status, page_count, error_message } = event.data
    // Show it right away. The list is also reloaded below.
    queryClient.setQueriesData<DocumentPage>(
      { queryKey: ['documents'] },
      (page) =>
        page && {
          ...page,
          items: page.items.map((item) =>
            item.id === id ? { ...item, status, page_count, error_message } : item,
          ),
        },
    )
    if (status === 'ready') toast.success(`${filename} is ready`)
    if (status === 'failed') toast.error(`${filename} couldn’t be processed`)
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
