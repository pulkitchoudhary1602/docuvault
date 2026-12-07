interface Props {
  offset: number
  /** How many things are on this page. */
  count: number
  total: number
  /** What they are. */
  noun?: string
  /** Left out on the first page. */
  onPrevious?: () => void
  /** Left out on the last page. */
  onNext?: () => void
}

export default function Pagination(props: Props) {
  const { offset, count, total, noun = 'document', onPrevious, onNext } = props

  return (
    <nav aria-label="Pages" className="mt-6 flex flex-wrap items-center gap-3">
      <p className="mr-auto text-muted">
        {offset + 1}–{offset + count} of {total} {total === 1 ? noun : `${noun}s`}
      </p>
      <button type="button" className="button-quiet" disabled={!onPrevious} onClick={onPrevious}>
        Previous
      </button>
      <button type="button" className="button-quiet" disabled={!onNext} onClick={onNext}>
        Next
      </button>
    </nav>
  )
}
