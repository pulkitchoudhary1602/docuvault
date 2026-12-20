import { authHeaders, BASE_URL, connectionError, readResponse, request, session } from './client'
import type { DocumentRead, DownloadUrl, Page, SharedDocumentRead } from './types'

interface ListParams {
  limit: number
  offset: number
}

function query({ limit, offset }: ListParams): string {
  return `?${new URLSearchParams({ limit: String(limit), offset: String(offset) })}`
}

export function listDocuments(params: ListParams, signal?: AbortSignal) {
  return request<Page<DocumentRead>>(`/documents${query(params)}`, { signal })
}

export function listSharedWithMe(params: ListParams, signal?: AbortSignal) {
  return request<Page<SharedDocumentRead>>(`/documents/shared-with-me${query(params)}`, { signal })
}

export function getDocument(id: string, signal?: AbortSignal) {
  return request<DocumentRead>(`/documents/${id}`, { signal })
}

export function renameDocument(id: string, filename: string) {
  return request<DocumentRead>(`/documents/${id}`, { method: 'PATCH', body: { filename } })
}

export function deleteDocument(id: string) {
  return request<void>(`/documents/${id}`, { method: 'DELETE' })
}

/** Get a link that downloads the file, or with inline shows it in the browser (PDF and text
 * only). It works for a few minutes. */
export function getDownloadUrl(id: string, { inline = false }: { inline?: boolean } = {}) {
  return request<DownloadUrl>(`/documents/${id}/download${inline ? '?inline=true' : ''}`)
}

interface UploadOptions {
  /** Called with a number from 0 to 1. */
  onProgress?: (fraction: number) => void
  signal?: AbortSignal
}

/** Uses XMLHttpRequest, because fetch can't report the progress of an upload. */
export function uploadDocument(file: File, { onProgress, signal }: UploadOptions = {}) {
  return new Promise<DocumentRead>((resolve, reject) => {
    const aborted = () => reject(new DOMException('The upload was cancelled', 'AbortError'))
    if (signal?.aborted) {
      aborted()
      return
    }
    const token = session.getToken()
    const xhr = new XMLHttpRequest()
    xhr.open('POST', `${BASE_URL}/documents`)
    xhr.setRequestHeader('Accept', 'application/json')
    for (const [name, value] of Object.entries(authHeaders(token))) {
      xhr.setRequestHeader(name, value)
    }

    const abort = () => xhr.abort()
    signal?.addEventListener('abort', abort)
    xhr.onloadend = () => signal?.removeEventListener('abort', abort)
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress?.(event.loaded / event.total)
    }
    xhr.onabort = aborted
    xhr.onerror = () => reject(connectionError())
    xhr.onload = () => {
      try {
        resolve(
          readResponse<DocumentRead>({
            status: xhr.status,
            text: xhr.responseText,
            getHeader: (name) => xhr.getResponseHeader(name),
            token,
          }),
        )
      } catch (error) {
        reject(error)
      }
    }

    const body = new FormData()
    body.append('file', file)
    xhr.send(body)
  })
}
