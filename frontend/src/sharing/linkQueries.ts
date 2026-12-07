import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import * as api from '../api/links'
import type { DocumentLink } from '../api/types'
import { useToast } from '../components/useToast'
import { shareErrorText } from './errors'

const linkKey = (documentId: string) => ['link', documentId] as const

export function useLink(documentId: string) {
  return useQuery({
    queryKey: linkKey(documentId),
    queryFn: ({ signal }) => api.getLink(documentId, signal),
  })
}

export type LinkAction = 'enable' | 'regenerate' | 'disable'

const ACTIONS: Record<
  LinkAction,
  { run: (documentId: string) => Promise<DocumentLink>; success: string; failure: string }
> = {
  enable: {
    run: (id) => api.enableLink(id),
    success: 'Link turned on',
    failure: 'Couldn’t turn on the link',
  },
  regenerate: {
    run: (id) => api.regenerateLink(id),
    success: 'New link created',
    failure: 'Couldn’t create a new link',
  },
  disable: {
    run: async (id) => {
      await api.disableLink(id)
      return { enabled: false, token: null }
    },
    success: 'Link turned off',
    failure: 'Couldn’t turn off the link',
  },
}

export function useChangeLink(documentId: string) {
  const queryClient = useQueryClient()
  const toast = useToast()
  const queryKey = linkKey(documentId)
  return useMutation({
    mutationFn: (action: LinkAction) => ACTIONS[action].run(documentId),
    onSuccess: (link, action) => {
      queryClient.setQueryData<DocumentLink>(queryKey, link)
      toast.success(ACTIONS[action].success)
    },
    onError: (error, action) =>
      toast.error(`${ACTIONS[action].failure}: ${shareErrorText(error)}`),
    onSettled: () => void queryClient.invalidateQueries({ queryKey }),
  })
}
