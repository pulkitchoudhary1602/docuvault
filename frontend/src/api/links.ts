import { request } from './client'
import type { DocumentLink, DownloadUrl, PublicDocument } from './types'

// --- For the owner ---

export function getLink(documentId: string, signal?: AbortSignal) {
  return request<DocumentLink>(`/documents/${documentId}/link`, { signal })
}

export function enableLink(documentId: string) {
  return request<DocumentLink>(`/documents/${documentId}/link`, { method: 'PUT' })
}

/** Replace the link. The old one stops working. */
export function regenerateLink(documentId: string) {
  return request<DocumentLink>(`/documents/${documentId}/link/regenerate`, { method: 'POST' })
}

export function disableLink(documentId: string) {
  return request<void>(`/documents/${documentId}/link`, { method: 'DELETE' })
}

// --- For everyone ---

// auth: false sends no Authorization header, and then a 401 doesn't log out either.
function publicRequest<T>(token: string, path = '', signal?: AbortSignal) {
  return request<T>(`/public/links/${encodeURIComponent(token)}${path}`, { auth: false, signal })
}

export function getPublicDocument(token: string, signal?: AbortSignal) {
  return publicRequest<PublicDocument>(token, '', signal)
}

export function getPublicDownloadUrl(token: string, { inline = false }: { inline?: boolean } = {}) {
  return publicRequest<DownloadUrl>(token, inline ? '/download?inline=true' : '/download')
}
