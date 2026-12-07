import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { ApiError } from '../api/client'
import { searchDocuments } from '../api/search'
import type { SearchParams } from './params'

// How long to wait after a 429 that doesn't say
const DEFAULT_WAIT_SECONDS = 5

export type Search = ReturnType<typeof useSearch>

/** Runs a search. After a 429, it waits for as long as the server asks to. */
export function useSearch({ q, limit, offset, scope }: SearchParams, enabled = true) {
  const [seenError, setSeenError] = useState<unknown>(null)
  const [rateLimit, setRateLimit] = useState<ApiError | null>(null)

  const query = useQuery({
    queryKey: ['search', q, limit, offset, scope],
    // The signal cancels the request when the query changes.
    queryFn: ({ signal }) => searchDocuments(q, limit, offset, signal, scope),
    placeholderData: keepPreviousData, // no flicker while typing
    refetchOnWindowFocus: false, // would use up the rate limit
    enabled: enabled && rateLimit === null,
  })

  if (query.error !== seenError) {
    setSeenError(query.error)
    if (query.error instanceof ApiError && query.error.status === 429) {
      setRateLimit(query.error)
    }
  }
  useEffect(() => {
    if (!rateLimit) return
    const seconds = rateLimit.retryAfter ?? DEFAULT_WAIT_SECONDS
    const timer = setTimeout(() => setRateLimit(null), seconds * 1000)
    return () => clearTimeout(timer)
  }, [rateLimit])

  const { data, isPlaceholderData, isFetching } = query
  const error = rateLimit ?? query.error
  const response = data?.data

  function announcement(): string {
    if (!response) return ''
    const { total, query: searched } = response
    if (total === 0) return `No documents match “${searched}”`
    return `${total} ${total === 1 ? 'document matches' : 'documents match'} “${searched}”`
  }

  return {
    response,
    headers: data?.headers,
    results: response?.results ?? [],
    announcement: announcement(),
    isPlaceholderData,
    isFetching,
    /** Set while waiting after a 429. */
    rateLimit,
    // If we have the right results anyway, an error while refreshing them doesn't matter.
    error: !data || isPlaceholderData ? error : null,
    retry: () => void query.refetch(),
  }
}
