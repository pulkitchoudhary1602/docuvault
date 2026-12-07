import { useEffect, useRef, useState } from 'react'
import { uploadDocument } from '../api/documents'
import { useToast } from '../components/useToast'
import { errorText } from '../lib/errors'
import { validateUpload } from '../lib/files'
import { useRefreshMyDocuments } from './queries'

export interface UploadItem {
  id: number
  filename: string
  status: 'waiting' | 'uploading' | 'done' | 'error'
  progress: number // from 0 to 1
  error?: string
}

/** Uploads files one after another. Logging out cancels the rest. */
export function useUploadQueue() {
  const toast = useToast()
  const refresh = useRefreshMyDocuments()
  const [items, setItems] = useState<UploadItem[]>([])
  const waiting = useRef<{ id: number; file: File }[]>([])
  const running = useRef(false)
  const nextId = useRef(1)
  const controller = useRef<AbortController | null>(null)

  useEffect(() => {
    const current = new AbortController()
    controller.current = current
    return () => {
      current.abort()
      waiting.current = []
    }
  }, [])

  function update(id: number, changes: Partial<UploadItem>) {
    setItems((current) => current.map((item) => (item.id === id ? { ...item, ...changes } : item)))
  }

  async function uploadOne(id: number, file: File) {
    const signal = controller.current?.signal
    update(id, { status: 'uploading' })
    try {
      await uploadDocument(file, { signal, onProgress: (progress) => update(id, { progress }) })
      update(id, { status: 'done', progress: 1 })
      toast.success(`Uploaded ${file.name}`)
      void refresh()
    } catch (error) {
      if (signal?.aborted) return
      const message = errorText(error)
      update(id, { status: 'error', error: message })
      toast.error(`Couldn’t upload ${file.name}: ${message}`)
    }
  }

  async function run() {
    if (running.current) return
    running.current = true
    for (let next = waiting.current.shift(); next; next = waiting.current.shift()) {
      await uploadOne(next.id, next.file)
    }
    running.current = false
  }

  function add(files: File[]) {
    const added = files.map((file): UploadItem => {
      const id = nextId.current++
      const error = validateUpload(file)
      if (error) return { id, filename: file.name, status: 'error', progress: 0, error }
      waiting.current.push({ id, file })
      return { id, filename: file.name, status: 'waiting', progress: 0 }
    })
    setItems((current) => [...current, ...added])
    void run()
  }

  function clearFinished() {
    setItems((current) =>
      current.filter((item) => item.status === 'waiting' || item.status === 'uploading'),
    )
  }

  return { items, add, clearFinished }
}
