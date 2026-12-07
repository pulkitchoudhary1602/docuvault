import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import * as api from '../api/shares'
import type { Permission, Share } from '../api/types'
import { useAuth } from '../auth/useAuth'
import { useToast } from '../components/useToast'
import type { ListedDocument } from '../documents/queries'
import { shareErrorText } from './errors'

// Not below "documents": everything there is a page of documents.
const sharesKey = (documentId: string) => ['shares', documentId] as const

export function useShares(documentId: string) {
  return useQuery({
    queryKey: sharesKey(documentId),
    queryFn: ({ signal }) => api.listShares(documentId, signal),
  })
}

/** Returns a function that reloads everything that depends on who has access. */
function useRefresh() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all(
      ['shares', 'documents', 'search'].map((key) =>
        queryClient.invalidateQueries({ queryKey: [key] }),
      ),
    )
}

/** Returns a function that changes the list right away, before it's reloaded. */
function useUpdateShares(documentId: string) {
  const queryClient = useQueryClient()
  return (update: (shares: Share[]) => Share[]) =>
    queryClient.setQueryData<Share[]>(sharesKey(documentId), (shares) => shares && update(shares))
}

interface CreateInput {
  email: string
  permission: Permission
}

/** The form shows the errors. */
export function useCreateShare({ id, filename }: ListedDocument) {
  const toast = useToast()
  const refresh = useRefresh()
  const updateShares = useUpdateShares(id)
  return useMutation({
    mutationFn: ({ email, permission }: CreateInput) => api.createShare(id, email, permission),
    onSuccess: (share) => {
      updateShares((shares) => [
        ...shares.filter(({ user_id }) => user_id !== share.user_id),
        share,
      ])
      toast.success(`Shared ${filename} with ${share.email}`)
    },
    onSettled: () => void refresh(),
  })
}

export function useChangeShare({ id }: ListedDocument, { email }: Share) {
  const toast = useToast()
  const refresh = useRefresh()
  const updateShares = useUpdateShares(id)
  return useMutation({
    mutationFn: (permission: Permission) => api.changeShare(id, email, permission),
    onSuccess: (changed) => {
      updateShares((shares) =>
        shares.map((share) => (share.user_id === changed.user_id ? changed : share)),
      )
      toast.success(`${email} can now ${changed.permission} this document`)
    },
    onError: (error) =>
      toast.error(`Couldn’t change access for ${email}: ${shareErrorText(error)}`),
    onSettled: () => void refresh(),
  })
}

export function useRemoveShare(
  { id }: ListedDocument,
  { user_id, email }: Share,
  onRemoved: () => void,
) {
  const toast = useToast()
  const refresh = useRefresh()
  const updateShares = useUpdateShares(id)
  return useMutation({
    mutationFn: async () => {
      try {
        await api.removeShare(id, user_id)
      } catch (error) {
        // They may have left in the meantime. That's just as good.
        if (!(error instanceof ApiError && error.detail === 'Share not found')) throw error
      }
    },
    onSuccess: () => {
      onRemoved()
      updateShares((shares) => shares.filter((share) => share.user_id !== user_id))
      toast.success(`Removed ${email}`)
    },
    onError: (error) => toast.error(`Couldn’t remove ${email}: ${shareErrorText(error)}`),
    onSettled: () => void refresh(),
  })
}

export function useLeaveDocument({ id, filename }: ListedDocument) {
  const { user } = useAuth()
  const toast = useToast()
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async () => {
      if (!user) throw new Error('Log in again.')
      try {
        await api.leaveDocument(id, user.id)
      } catch (error) {
        // The owner may have removed us, or deleted the document, in the meantime.
        if (!(error instanceof ApiError && error.status === 404)) throw error
      }
    },
    onSuccess: () => toast.success(`Left ${filename}`),
    onError: (error) => toast.error(`Couldn’t leave ${filename}: ${shareErrorText(error)}`),
    onSettled: () => refresh(),
  })
}
