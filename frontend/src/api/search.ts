import { requestWithHeaders } from './client'
import type { SearchResponse, SearchScope } from './types'

/** Also returns the X-Cache and X-Request-ID headers, for debugging. */
export function searchDocuments(
  q: string,
  limit: number,
  offset: number,
  signal?: AbortSignal,
  scope: SearchScope = 'all',
) {
  const params = new URLSearchParams({ q, limit: String(limit), offset: String(offset) })
  if (scope !== 'all') params.set('scope', scope)
  return requestWithHeaders<SearchResponse, 'X-Cache' | 'X-Request-ID'>(
    `/search?${params}`,
    ['X-Cache', 'X-Request-ID'],
    { signal },
  )
}
