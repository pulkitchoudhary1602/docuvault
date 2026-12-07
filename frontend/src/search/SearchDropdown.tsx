import { useEffect, useRef, type ReactNode } from 'react'
import type { SearchDocument } from '../api/types'
import { StatusBadge } from '../documents/badges'
import Highlighted from './Highlighted'
import MatchBadges from './MatchBadges'
import { MIN_QUERY_LENGTH } from './params'
import type { Search } from './useSearch'

interface Props {
  id: string
  text: string
  /** Whether the text is long enough. */
  canSearch: boolean
  search: Search
  activeIndex: number
  onHover: (index: number) => void
  onChoose: () => void
}

export default function SearchDropdown(props: Props) {
  const { id, text, canSearch, search, activeIndex, onHover, onChoose } = props
  // After an error, older results would be misleading.
  const results = search.error ? [] : search.results

  const optionProps = (index: number) => ({
    id: `${id}-option-${index}`,
    active: index === activeIndex,
    onHover: () => onHover(index),
    onChoose,
  })

  return (
    <div className="absolute inset-x-0 top-full z-20 mt-1 max-h-[70dvh] overflow-y-auto rounded-lg border border-edge bg-white shadow-lg">
      {canSearch ? <Message search={search} /> : <Hint />}
      {canSearch && (
        <ul
          role="listbox"
          id={`${id}-list`}
          aria-label="Search results"
          aria-busy={search.isFetching}
        >
          {results.map((result, index) => (
            <Option key={result.document_id} {...optionProps(index)}>
              <ResultRow result={result} />
            </Option>
          ))}
          <Option {...optionProps(results.length)}>
            <span className="font-semibold text-accent wrap-anywhere">
              See all results for “{text}”
            </span>
          </Option>
        </ul>
      )}
    </div>
  )
}

function Hint() {
  return <p className="px-3 py-2 text-muted">Type at least {MIN_QUERY_LENGTH} characters</p>
}

/** What to show when there are no results: why that is. */
function Message({ search }: { search: Search }) {
  if (search.rateLimit && search.error) {
    const seconds = search.rateLimit.retryAfter
    const wait = seconds === null ? 'a few seconds' : `${seconds} second${seconds === 1 ? '' : 's'}`
    return (
      <p role="alert" className="px-3 py-2 text-danger">
        Too many searches, wait {wait}
      </p>
    )
  }
  if (search.error) {
    return (
      <p className="flex items-center justify-between gap-3 px-3 py-2">
        <span role="alert" className="text-danger">
          The search failed.
        </span>
        <button
          type="button"
          className="button-link"
          disabled={search.isFetching}
          onClick={search.retry}
        >
          Retry
        </button>
      </p>
    )
  }
  if (search.results.length > 0) return null
  if (!search.response || search.isPlaceholderData) {
    return (
      <p className="flex items-center gap-2 px-3 py-2 text-muted">
        <span
          aria-hidden="true"
          className="size-3 animate-spin rounded-full border-2 border-muted border-t-transparent motion-reduce:animate-none"
        />
        Searching…
      </p>
    )
  }
  return <p className="px-3 py-2 text-muted">No documents match</p>
}

interface OptionProps {
  id: string
  active: boolean
  onHover: () => void
  onChoose: () => void
  children: ReactNode
}

// The arrow keys in the search box move between the options, so they don't need focus.
function Option({ id, active, onHover, onChoose, children }: OptionProps) {
  const ref = useRef<HTMLLIElement>(null)
  useEffect(() => {
    if (active) ref.current?.scrollIntoView({ block: 'nearest' })
  }, [active])

  return (
    <li
      ref={ref}
      id={id}
      role="option"
      aria-selected={active}
      className={`cursor-pointer border-t border-tab px-3 py-2 first:border-t-0 ${
        active ? 'bg-desk' : ''
      }`}
      onMouseMove={onHover}
      onMouseDown={(event) => event.preventDefault()} // the focus stays in the search box
      onClick={onChoose}
    >
      {children}
    </li>
  )
}

function ResultRow({ result }: { result: SearchDocument }) {
  return (
    <>
      <p className="font-semibold wrap-anywhere">
        <Highlighted text={result.filename_highlighted} />
      </p>
      <div className="mt-1 flex flex-wrap gap-1.5">
        <StatusBadge status={result.status} error_message={null} />
        <MatchBadges matchedIn={result.matched_in} />
      </div>
      {result.hits.length > 0 && (
        <p className="mt-1 truncate text-sm text-muted">
          <Highlighted text={result.hits[0].snippet} />
        </p>
      )}
    </>
  )
}
