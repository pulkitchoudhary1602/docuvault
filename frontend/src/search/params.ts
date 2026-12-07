import type { SearchScope } from '../api/types'

export const MIN_QUERY_LENGTH = 2
export const MAX_QUERY_LENGTH = 200
const PAGE_SIZE = 10
const MAX_LIMIT = 50

export interface SearchParams {
  q: string
  limit: number
  offset: number
  scope: SearchScope
}

function readInteger(value: string | null, fallback: number): number {
  return value && /^\d{1,9}$/.test(value) ? Number(value) : fallback
}

/** Read the parameters from the URL, which anyone may have edited. */
export function readSearchParams(params: URLSearchParams): SearchParams {
  const limit = readInteger(params.get('limit'), PAGE_SIZE)
  const scope = params.get('scope')
  return {
    q: (params.get('q') ?? '').trim(),
    limit: limit >= 1 && limit <= MAX_LIMIT ? limit : PAGE_SIZE,
    offset: readInteger(params.get('offset'), 0),
    scope: scope === 'name' || scope === 'content' ? scope : 'all',
  }
}

export function searchUrl({
  q = '',
  limit = PAGE_SIZE,
  offset = 0,
  scope = 'all',
}: Partial<SearchParams>): string {
  const params = new URLSearchParams({ q })
  if (scope !== 'all') params.set('scope', scope)
  if (limit !== PAGE_SIZE) params.set('limit', String(limit))
  if (offset > 0) params.set('offset', String(offset))
  return `/search?${params}`
}
