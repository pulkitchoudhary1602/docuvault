import { useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useDebouncedCallback } from '../lib/useDebouncedCallback'
import { MAX_QUERY_LENGTH, MIN_QUERY_LENGTH, readSearchParams, searchUrl } from './params'
import SearchDropdown from './SearchDropdown'
import { useSearch } from './useSearch'

const DEBOUNCE_MS = 200
const DROPDOWN_SIZE = 6

/**
 * The search box in the header. It shows results in a dropdown, except on the search page:
 * there, typing updates the page itself.
 */
export default function SearchBox() {
  const navigate = useNavigate()
  const location = useLocation()
  const onSearchPage = location.pathname === '/search'
  const { q: pageQuery, scope } = readSearchParams(new URLSearchParams(location.search))
  const urlQuery = onSearchPage ? pageQuery : ''

  const id = useId()
  const container = useRef<HTMLDivElement>(null)
  const [value, setValue] = useState(urlQuery)
  const [seenQuery, setSeenQuery] = useState(urlQuery)
  const [sentQuery, setSentQuery] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1) // -1: no row is highlighted
  const [dropdownQuery, setDropdownQuery] = useState('')

  // Show the URL's query after Back, a link and so on. But if the change is our own, leave
  // the input alone: the user may have typed more by now.
  if (urlQuery !== seenQuery) {
    setSeenQuery(urlQuery)
    setSentQuery(null)
    if (urlQuery !== sentQuery) {
      setValue(urlQuery)
      setOpen(false)
    }
  }

  const text = value.trim()
  const showDropdown = open && !onSearchPage && text !== ''
  const canSearch = text.length >= MIN_QUERY_LENGTH
  const search = useSearch(
    { q: dropdownQuery, limit: DROPDOWN_SIZE, offset: 0, scope: 'all' },
    showDropdown && canSearch && dropdownQuery.length >= MIN_QUERY_LENGTH,
  )
  // The last option is "See all results".
  const optionCount = canSearch ? (search.error ? 0 : search.results.length) + 1 : 0
  const active = activeIndex < optionCount ? activeIndex : -1

  function goToResults() {
    setOpen(false)
    if (!canSearch || text === urlQuery) return
    setSentQuery(text)
    void navigate(searchUrl({ q: text, scope: onSearchPage ? scope : 'all' }), {
      // Back should leave the search, not undo it letter by letter.
      replace: onSearchPage,
    })
  }

  const debounced = useDebouncedCallback(() => {
    if (onSearchPage) goToResults()
    else setDropdownQuery(text)
  }, DEBOUNCE_MS)

  // Don't pull the user back if they leave the search page right after typing.
  useEffect(() => {
    if (!onSearchPage) debounced.cancel()
  }, [onSearchPage, location.key, debounced])

  useEffect(() => {
    if (!showDropdown) return
    function closeIfOutside(event: Event) {
      if (event.target instanceof Node && !container.current?.contains(event.target)) {
        setOpen(false)
      }
    }
    // focusin is for leaving with the Tab key.
    document.addEventListener('pointerdown', closeIfOutside)
    document.addEventListener('focusin', closeIfOutside)
    return () => {
      document.removeEventListener('pointerdown', closeIfOutside)
      document.removeEventListener('focusin', closeIfOutside)
    }
  }, [showDropdown])

  function handleChange(newValue: string) {
    setValue(newValue)
    setOpen(!onSearchPage)
    setActiveIndex(-1)
    if (newValue.trim()) debounced.run()
    else debounced.cancel()
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    debounced.cancel()
    goToResults()
  }

  function handleKeyDown(event: KeyboardEvent) {
    // While composing (for example, Japanese), these keys belong to the input method.
    if (event.nativeEvent.isComposing || onSearchPage) return
    if (event.key === 'Escape' && showDropdown) {
      event.preventDefault() // or the browser would empty the box
      setOpen(false)
      setActiveIndex(-1)
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (!showDropdown) {
        setOpen(true)
        debounced.run() // it may have been closed before searching
      } else if (optionCount > 0) {
        const step = event.key === 'ArrowDown' ? 1 : -1
        const start = active === -1 && step === -1 ? 0 : active
        setActiveIndex((start + step + optionCount) % optionCount)
      }
    }
    // Enter submits the form. That's right for every row, because there is no page for a
    // single document: they all lead to the search page.
  }

  return (
    <div ref={container} className="relative">
      <form role="search" onSubmit={handleSubmit}>
        <input
          type="search"
          role="combobox"
          aria-label="Search documents"
          aria-autocomplete="list"
          aria-expanded={showDropdown && canSearch}
          aria-controls={showDropdown && canSearch ? `${id}-list` : undefined}
          aria-activedescendant={
            showDropdown && active >= 0 ? `${id}-option-${active}` : undefined
          }
          autoComplete="off"
          placeholder="Search documents"
          className="w-full rounded border border-edge bg-white px-3 py-1.5 placeholder:text-muted"
          maxLength={MAX_QUERY_LENGTH}
          value={value}
          onChange={(event) => handleChange(event.target.value)}
          onKeyDown={handleKeyDown}
        />
      </form>
      {showDropdown && (
        <SearchDropdown
          id={id}
          text={text}
          canSearch={canSearch}
          search={search}
          activeIndex={active}
          onHover={setActiveIndex}
          onChoose={() => {
            debounced.cancel()
            goToResults()
          }}
        />
      )}
      {/* Always there, because screen readers only notice changes inside it. */}
      <p aria-live="polite" className="sr-only">
        {showDropdown && canSearch && !search.isPlaceholderData && search.announcement}
      </p>
    </div>
  )
}
