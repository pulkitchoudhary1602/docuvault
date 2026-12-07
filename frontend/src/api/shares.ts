import { request } from './client'
import type { Permission, Share } from './types'

export function listShares(documentId: string, signal?: AbortSignal) {
  return request<Share[]>(`/documents/${documentId}/shares`, { signal })
}

export function createShare(documentId: string, email: string, permission: Permission) {
  return request<Share>(`/documents/${documentId}/shares`, {
    method: 'POST',
    body: { email, permission },
  })
}

/** For the server, sharing again with the same person changes the permission. */
export function changeShare(documentId: string, email: string, permission: Permission) {
  return createShare(documentId, email, permission)
}

export function removeShare(documentId: string, userId: string) {
  return request<void>(`/documents/${documentId}/shares/${userId}`, { method: 'DELETE' })
}

/** Give up access to someone else's document. This is done by removing your own share. */
export function leaveDocument(documentId: string, myUserId: string) {
  return removeShare(documentId, myUserId)
}
