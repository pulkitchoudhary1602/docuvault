import { useEffect, useRef, useState, type FormEvent } from 'react'
import { splitFilename } from '../lib/files'

const MAX_LENGTH = 255

interface Props {
  filename: string
  onSave: (filename: string) => void
  onCancel: () => void
}

/** Edits the name without its extension, which the server doesn't let you change. */
export default function RenameForm({ filename, onSave, onCancel }: Props) {
  const { stem, extension } = splitFilename(filename)
  const [value, setValue] = useState(stem)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => inputRef.current?.select(), [])

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    const newStem = value.trim()
    if (!newStem || newStem === stem) onCancel()
    else onSave(newStem + extension)
  }

  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={handleSubmit}
      onKeyDown={(event) => {
        if (event.key === 'Escape') onCancel()
      }}
    >
      <span className="flex min-w-0 items-center gap-1">
        <input
          ref={inputRef}
          aria-label={`New name for ${filename}`}
          className="w-full min-w-32 rounded border border-edge bg-white px-2 py-1"
          maxLength={MAX_LENGTH - extension.length}
          value={value}
          onChange={(event) => setValue(event.target.value)}
        />
        <span className="text-muted">{extension}</span>
      </span>
      <span>
        <button type="submit" className="button-link">
          Save
        </button>
        <button type="button" className="button-link" onClick={onCancel}>
          Cancel
        </button>
      </span>
    </form>
  )
}
