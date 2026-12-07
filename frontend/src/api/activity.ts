import { request } from './client'
import type { ActivityEvent, Page } from './types'

export interface ActivityQuery {
  documentId?: string
  /** Any of these. Empty for all. */
  actions?: string[]
  /** From this time on */
  since?: string
  /** Before this time */
  until?: string
  limit: number
  offset: number
}

export function listActivity(query: ActivityQuery, signal?: AbortSignal) {
  const params = new URLSearchParams({
    limit: String(query.limit),
    offset: String(query.offset),
  })
  if (query.documentId) params.set('document_id', query.documentId)
  for (const action of query.actions ?? []) params.append('action', action)
  if (query.since) params.set('since', query.since)
  if (query.until) params.set('until', query.until)
  return request<Page<ActivityEvent>>(`/activity?${params}`, { signal })
}

export function listDocumentActivity(documentId: string, limit: number, signal?: AbortSignal) {
  return request<Page<ActivityEvent>>(`/documents/${documentId}/activity?limit=${limit}`, {
    signal,
  })
}
