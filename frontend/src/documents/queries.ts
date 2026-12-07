import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import * as api from '../api/documents'
import type { DocumentRead, Page } from '../api/types'
import { useToast } from '../components/useToast'
import { errorText } from '../lib/errors'

export const PAGE_SIZE = 10
const POLL_INTERVAL_MS = 3000

export type DocumentView = 'mine' | 'shared'

/** A document in either view. Only shared ones have an owner_email. */
export type ListedDocument = DocumentRead & { owner_email?: string }
type DocumentPage = Page<ListedDocument>

const keys = {
  all: ['documents'] as const,
  view: (view: DocumentView) => ['documents', view] as const,
  page: (view: DocumentView, page: number) => ['documents', view, page] as const,
}

interface PolledQuery {
  state: { data: DocumentPage | undefined }
}

/**
 * Refetches a list while any document in it is processing. Returns the query's
 * refetchInterval. WebSocket notifications can replace this later.
 */
export function useDocumentsPolling() {
  return (query: PolledQuery) =>
    query.state.data?.items.some((document) => document.status === 'processing')
      ? POLL_INTERVAL_MS
      : false
}

export function useDocuments(view: DocumentView, page: number) {
  const refetchInterval = useDocumentsPolling()
  return useQuery<DocumentPage>({
    queryKey: keys.page(view, page),
    queryFn: ({ signal }) => {
      const list = view === 'mine' ? api.listDocuments : api.listSharedWithMe
      return list({ limit: PAGE_SIZE, offset: page * PAGE_SIZE }, signal)
    },
    placeholderData: keepPreviousData, // show the old page until the new one is here
    refetchInterval,
  })
}

/** Returns a function that reloads "My documents", to call after an upload. */
export function useRefreshMyDocuments() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({ queryKey: keys.view('mine') })
}

interface RenameInput {
  id: string
  filename: string
}

export function useRenameDocument() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: ({ id, filename }: RenameInput) => api.renameDocument(id, filename),
    // Show the new name right away, and go back to the old one if it fails.
    onMutate: async ({ id, filename }) => {
      // A running refetch would bring back the old name.
      await queryClient.cancelQueries({ queryKey: keys.all })
      const previous = queryClient.getQueriesData<DocumentPage>({ queryKey: keys.all })
      queryClient.setQueriesData<DocumentPage>(
        { queryKey: keys.all },
        (page) =>
          page && {
            ...page,
            items: page.items.map((item) => (item.id === id ? { ...item, filename } : item)),
          },
      )
      return { previous }
    },
    onSuccess: (document) => toast.success(`Renamed to ${document.filename}`),
    onError: (error, _input, context) => {
      for (const [key, page] of context?.previous ?? []) queryClient.setQueryData(key, page)
      toast.error(`Couldn’t rename: ${errorText(error)}`)
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: keys.all }),
  })
}

export function useDeleteDocument() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: (document: ListedDocument) => api.deleteDocument(document.id),
    onSuccess: (_result, document) => toast.success(`Deleted ${document.filename}`),
    onError: (error, document) =>
      toast.error(`Couldn’t delete ${document.filename}: ${errorText(error)}`),
    onSettled: () => queryClient.invalidateQueries({ queryKey: keys.view('mine') }),
  })
}

export function useDownloadDocument() {
  const toast = useToast()
  return useMutation({
    mutationFn: async (document: Pick<ListedDocument, 'id' | 'filename'>) => {
      const { url } = await api.getDownloadUrl(document.id)
      openInNewTab(url)
    },
    onError: (error, document) =>
      toast.error(`Couldn’t download ${document.filename}: ${errorText(error)}`),
  })
}

function openInNewTab(url: string) {
  // Never open something like "javascript:...".
  if (!/^https?:\/\//i.test(url)) throw new Error('The download link is invalid.')
  const link = window.document.createElement('a')
  link.href = url
  link.target = '_blank'
  link.rel = 'noopener noreferrer'
  link.click()
}
