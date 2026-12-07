import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'
import { useAuth } from '../auth/useAuth'
import { useToast } from '../components/useToast'
import { NotificationClient, type ConnectionState } from './client'
import { handleEvent, parseEvent, refetchAll } from './events'
import { ConnectionContext } from './useConnectionState'

/** Keeps the documents up to date while someone is logged in. */
export default function NotificationsProvider({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth()
  const queryClient = useQueryClient()
  const toast = useToast()
  const [state, setState] = useState<ConnectionState>('connecting')
  const userId = user?.id

  useEffect(() => {
    if (!userId) return
    const client = new NotificationClient({
      onState: setState,
      onLive: (isReconnect) => {
        if (isReconnect) refetchAll(queryClient)
        // Something may also have changed between loading the page and connecting.
        else void queryClient.invalidateQueries({ queryKey: ['documents'] })
      },
      onMessage: (message) => {
        const event = parseEvent(message)
        if (event) handleEvent(event, queryClient, toast)
      },
      onUnauthorized: logout,
    })
    client.start()
    return () => client.stop()
  }, [userId, logout, queryClient, toast])

  return <ConnectionContext value={userId ? state : 'offline'}>{children}</ConnectionContext>
}
