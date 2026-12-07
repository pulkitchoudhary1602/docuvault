import { parseHighlights } from '../lib/highlight'

/** Shows text from the search, in which <mark> is around the matches. */
export default function Highlighted({ text }: { text: string }) {
  return parseHighlights(text).map((segment, index) =>
    segment.highlighted ? (
      <mark key={index} className="rounded-xs bg-amber-200 text-ink">
        {segment.text}
      </mark>
    ) : (
      <span key={index}>{segment.text}</span>
    ),
  )
}
