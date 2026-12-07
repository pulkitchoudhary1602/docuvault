import type { MatchedIn } from '../api/types'

const LABELS: Record<MatchedIn, string> = { name: 'Name', content: 'Content' }

/** Says where the search found the words. */
export default function MatchBadges({ matchedIn }: { matchedIn: MatchedIn[] }) {
  return matchedIn.map((place) => (
    <span
      key={place}
      className="inline-flex items-center rounded-full border border-edge px-2.5 py-0.5 text-sm font-semibold text-ink"
    >
      {LABELS[place]}
    </span>
  ))
}
