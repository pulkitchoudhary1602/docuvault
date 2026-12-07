import { useEffect } from 'react'
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import LoadError from '../components/LoadError'
import Pagination from '../components/Pagination'
import Skeleton from '../components/Skeleton'
import { useToast } from '../components/useToast'
import { MIN_QUERY_LENGTH, readSearchParams, searchUrl, type SearchParams } from '../search/params'
import ScopeSelector from '../search/ScopeSelector'
import SearchResult from '../search/SearchResult'
import SearchTips from '../search/SearchTips'
import { useSearch } from '../search/useSearch'

export default function SearchPage() {
  const [urlParams] = useSearchParams()
  const navigate = useNavigate()
  const params = readSearchParams(urlParams)

  return (
    <>
      <h1 className="mb-4 text-2xl font-bold">Search</h1>
      <ScopeSelector
        scope={params.scope}
        onChange={(scope) =>
          void navigate(searchUrl({ ...params, scope, offset: 0 }), { replace: true })
        }
      />
      {params.q.length < MIN_QUERY_LENGTH ? (
        <>
          <p className="mb-6">Type at least {MIN_QUERY_LENGTH} characters in the search box.</p>
          <SearchTips defaultOpen />
        </>
      ) : (
        <Results params={params} />
      )}
    </>
  )
}

function Results({ params }: { params: SearchParams }) {
  const navigate = useNavigate()
  const toast = useToast()
  const search = useSearch(params)
  const { response, headers, error, rateLimit, isFetching, isPlaceholderData } = search

  useEffect(() => {
    if (rateLimit) {
      const wait = rateLimit.retryAfter
      toast.error(
        `That’s a lot of searches. Try again in ${
          wait === null ? 'a moment' : `${wait} ${wait === 1 ? 'second' : 'seconds'}`
        }.`,
      )
    }
  }, [rateLimit, toast])

  function content() {
    if (error) {
      return (
        <LoadError
          message="The search failed."
          error={error}
          retrying={isFetching || rateLimit !== null}
          onRetry={search.retry}
        />
      )
    }
    if (!response) return <Skeleton label="Searching…" />
    const { results, total, limit, offset } = response
    if (total === 0) return <SearchTips defaultOpen />
    if (results.length === 0 && !isPlaceholderData) {
      // There are results, but fewer than the URL's offset.
      const lastOffset = Math.floor((total - 1) / limit) * limit
      // Not with the same offset: that would go on forever if the server says so.
      if (lastOffset < offset) {
        return <Navigate replace to={searchUrl({ ...params, offset: lastOffset })} />
      }
    }
    const goTo = (newOffset: number) => () =>
      void navigate(searchUrl({ ...params, offset: newOffset }))
    return (
      <>
        <div className="mb-4">
          <SearchTips />
        </div>
        <ul className="space-y-4">
          {results.map((result) => (
            <SearchResult key={result.document_id} result={result} />
          ))}
        </ul>
        <Pagination
          offset={offset}
          count={results.length}
          total={total}
          onPrevious={
            params.offset > 0 ? goTo(Math.max(0, params.offset - params.limit)) : undefined
          }
          onNext={
            params.offset + params.limit < total ? goTo(params.offset + params.limit) : undefined
          }
        />
      </>
    )
  }

  return (
    <>
      {/* Always there, because screen readers only notice changes inside it. */}
      <p aria-live="polite" className="mb-4 wrap-anywhere">
        {!error && search.announcement}
      </p>
      <div aria-busy={isFetching}>{content()}</div>
      {import.meta.env.DEV && headers && (
        <p className="mt-6 text-sm text-muted">
          Cache: {headers['X-Cache'] ?? 'unknown'}, request:{' '}
          {headers['X-Request-ID'] ?? 'unknown'}
        </p>
      )}
    </>
  )
}
