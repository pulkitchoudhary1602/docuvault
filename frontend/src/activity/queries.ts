import { keepPreviousData, useQuery } from '@tanstack/react-query'
import * as api from '../api/activity'

const DIALOG_SIZE = 10

export function useActivity(query: api.ActivityQuery) {
  return useQuery({
    queryKey: ['activity', 'all', query],
    queryFn: ({ signal }) => api.listActivity(query, signal),
    placeholderData: keepPreviousData,
  })
}

/** The latest events of one document. */
export function useDocumentActivity(documentId: string) {
  return useQuery({
    queryKey: ['activity', 'document', documentId],
    queryFn: ({ signal }) => api.listDocumentActivity(documentId, DIALOG_SIZE, signal),
  })
}
