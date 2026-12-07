import { createContext, useContext } from 'react'
import type { ConnectionState } from './client'

export const ConnectionContext = createContext<ConnectionState>('offline')

/** Whether we hear about changes as they happen ("live"). */
export function useConnectionState(): ConnectionState {
  return useContext(ConnectionContext)
}
