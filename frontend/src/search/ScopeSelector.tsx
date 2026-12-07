import type { SearchScope } from '../api/types'

const OPTIONS: [SearchScope, string][] = [
  ['all', 'All'],
  ['name', 'Names'],
  ['content', 'Contents'],
]

interface Props {
  scope: SearchScope
  onChange: (scope: SearchScope) => void
}

export default function ScopeSelector({ scope, onChange }: Props) {
  return (
    <fieldset className="mb-4 flex flex-wrap gap-x-5 gap-y-1">
      <legend className="sr-only">Where to search</legend>
      {OPTIONS.map(([value, label]) => (
        <label key={value} className="flex cursor-pointer items-center gap-2">
          <input
            type="radio"
            name="scope"
            className="size-4 accent-accent"
            checked={value === scope}
            onChange={() => onChange(value)}
          />
          {label}
        </label>
      ))}
    </fieldset>
  )
}
