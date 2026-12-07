import { useEffect, useState, type ChangeEvent, type DragEvent } from 'react'
import { ALLOWED_EXTENSIONS, MAX_UPLOAD_MB } from '../lib/files'
import type { UploadItem } from './useUploadQueue'

interface Props {
  items: UploadItem[]
  onAdd: (files: File[]) => void
  onClearFinished: () => void
}

export default function UploadArea({ items, onAdd, onClearFinished }: Props) {
  const [dragging, setDragging] = useState(false)

  // If a file is dropped next to the area, the browser would leave the app to open it.
  useEffect(() => {
    const prevent = (event: Event) => event.preventDefault()
    window.addEventListener('dragover', prevent)
    window.addEventListener('drop', prevent)
    return () => {
      window.removeEventListener('dragover', prevent)
      window.removeEventListener('drop', prevent)
    }
  }, [])

  function handleChange(event: ChangeEvent<HTMLInputElement>) {
    onAdd([...(event.target.files ?? [])])
    event.target.value = '' // so that the same file can be picked again
  }

  function handleDragLeave(event: DragEvent<HTMLElement>) {
    // Moving onto something inside the area also counts as leaving it.
    const target = event.relatedTarget
    if (!(target instanceof Node && event.currentTarget.contains(target))) setDragging(false)
  }

  function handleDrop(event: DragEvent) {
    event.preventDefault()
    setDragging(false)
    onAdd([...event.dataTransfer.files])
  }

  const hasFinished = items.some((item) => item.status === 'done' || item.status === 'error')

  return (
    <section aria-label="Upload" className="mb-6">
      <label
        className={`relative block cursor-pointer rounded-lg border-2 border-dashed border-edge px-4 py-8 text-center outline-accent focus-within:outline-2 focus-within:outline-offset-2 hover:bg-desk ${
          dragging ? 'border-accent bg-desk' : ''
        }`}
        onDragEnter={() => setDragging(true)}
        onDragLeave={handleDragLeave}
        onDragOver={(event) => event.preventDefault()}
        onDrop={handleDrop}
      >
        <input
          type="file"
          multiple
          accept={ALLOWED_EXTENSIONS.join(',')}
          className="sr-only"
          onChange={handleChange}
        />
        <span className="block font-semibold">Drop files here, or click to choose</span>
        <span className="block text-muted">PDF, TXT or DOCX, up to {MAX_UPLOAD_MB} MB each</span>
      </label>

      {items.length > 0 && (
        <div className="mt-4">
          <ul className="space-y-3">
            {items.map((item) => (
              <UploadRow key={item.id} item={item} />
            ))}
          </ul>
          {hasFinished && (
            <button type="button" className="button-link mt-3" onClick={onClearFinished}>
              Clear finished
            </button>
          )}
        </div>
      )}
    </section>
  )
}

function statusText({ status, progress, error }: UploadItem): string {
  if (status === 'waiting') return 'Waiting'
  if (status === 'done') return 'Uploaded'
  if (status === 'error') return error ?? 'Failed'
  return progress < 1 ? `${Math.floor(progress * 100)}%` : 'Finishing…'
}

function UploadRow({ item }: { item: UploadItem }) {
  return (
    <li>
      <div className="flex flex-wrap justify-between gap-x-4">
        <span className="min-w-0 break-all">{item.filename}</span>
        <span className={item.status === 'error' ? 'text-danger' : 'text-muted'}>
          {statusText(item)}
        </span>
      </div>
      {(item.status === 'waiting' || item.status === 'uploading') && (
        <progress
          aria-label={`Uploading ${item.filename}`}
          className="h-2 w-full accent-accent"
          max={1}
          value={item.progress}
        />
      )}
    </li>
  )
}
