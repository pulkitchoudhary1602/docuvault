import { createContext, useContext } from 'react'
import type { User } from '../api/types'

export interface Auth {
  user: User | null
  /** True while checking the saved token at startup. */
  loading: boolean
  /** Why that check failed, if not because of the token (for example, no connection). */
  startupError: string | null
  retry: () => void
  login: (email: string, password: string) => Promise<void>
  register: (email: string, password: string, inviteCode?: string) => Promise<void>
  logout: () => void
}

/** The account was created, but logging in to it failed. */
export class LoginAfterRegisterError extends Error {}

export const AuthContext = createContext<Auth | null>(null)

export function useAuth(): Auth {
  const auth = useContext(AuthContext)
  if (!auth) throw new Error('useAuth must be used inside AuthProvider')
  return auth
}
