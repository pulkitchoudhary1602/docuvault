import { useId, useState, type ReactNode } from 'react'
import type { ActivityEvent } from '../api/types'
import { useAllMyDocuments } from '../documents/queries'
import { GROUPS, isDay, type ActivityFilters, type Group } from './filters'

const control = 'w-full rounded border border-edge bg-white px-2 py-1.5'

interface Props {
  filters: ActivityFilters
  /** The ones on the page, if loaded. They know the names of deleted documents. */
  events: ActivityEvent[]
  onChange: (changes: Partial<ActivityFilters>) => void
}

export default function ActivityFilterBar({ filters, events, onChange }: Props) {
  const id = useId()
  return (
    <div role="group" aria-label="Filters" className="mb-6 flex flex-wrap gap-4">
      <Field id={`${id}-document`} label="Document">
        <DocumentSelect
          id={`${id}-document`}
          value={filters.document}
          events={events}
          onChange={(document) => onChange({ document })}
        />
      </Field>
      <Field id={`${id}-type`} label="Type">
        <select
          id={`${id}-type`}
          className={control}
          value={filters.group}
          onChange={(event) => onChange({ group: event.target.value as Group | '' })}
        >
          <option value="">All</option>
          {Object.entries(GROUPS).map(([group, { label }]) => (
            <option key={group} value={group}>
              {label}
            </option>
          ))}
        </select>
      </Field>
      <Field id={`${id}-from`} label="From">
        <DayInput id={`${id}-from`} value={filters.from} onChange={(from) => onChange({ from })} />
      </Field>
      <Field id={`${id}-to`} label="To">
        <DayInput id={`${id}-to`} value={filters.to} onChange={(to) => onChange({ to })} />
      </Field>
    </div>
  )
}

function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div className="max-w-64 min-w-40 flex-1">
      <label htmlFor={id} className="mb-1 block font-semibold">
        {label}
      </label>
      {children}
    </div>
  )
}

interface InputProps {
  id: string
  value: string
  onChange: (value: string) => void
}

function DocumentSelect({ id, value, events, onChange }: InputProps & Pick<Props, 'events'>) {
  const { data, isPending } = useAllMyDocuments()
  const documents = data?.items ?? []
  const isListed = documents.some((document) => document.id === value)
  const knownName = events.find((event) => event.document_id === value)?.filename

  return (
    <select
      id={id}
      className={control}
      value={value}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value="">All documents</option>
      {value && !isListed && (
        <option value={value}>
          {knownName ?? (isPending ? 'Loading…' : 'Deleted or unknown document')}
        </option>
      )}
      {documents.map((document) => (
        <option key={document.id} value={document.id}>
          {document.filename}
        </option>
      ))}
    </select>
  )
}

/** Keeps what's being typed to itself until it's a real day. */
function DayInput({ id, value, onChange }: InputProps) {
  const [typed, setTyped] = useState(value)
  const [seenValue, setSeenValue] = useState(value)
  if (value !== seenValue) {
    setSeenValue(value)
    setTyped(value)
  }

  return (
    <input
      id={id}
      type="date"
      className={control}
      value={typed}
      onChange={({ target }) => {
        setTyped(target.value)
        // Typing the year 2026 goes through the years 2, 20 and 202.
        if (target.value === '' || isDay(target.value)) onChange(target.value)
      }}
    />
  )
}
