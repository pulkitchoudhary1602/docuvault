import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { ApiError, request, session, setSessionExpiredHandler } from '../api/client'
import type { Token, User } from '../api/types'
import { AuthContext, LoginAfterRegisterError, type Auth } from './useAuth'

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const [user, setUser] = useState<User | null>(null)
  const [loading, setLoading] = useState(() => session.getToken() !== null)
  const [startupError, setStartupError] = useState<string | null>(null)
  const [startupAttempt, setStartupAttempt] = useState(0)

  const logout = useCallback(() => {
    session.clear()
    setUser(null)
    setStartupError(null)
    queryClient.clear() // the next user must not see this user's data
  }, [queryClient])

  useEffect(() => setSessionExpiredHandler(logout), [logout])

  // At startup: if there's a token from before a page refresh, find out whose it is.
  useEffect(() => {
    if (!session.getToken()) return
    const controller = new AbortController()
    request<User>('/auth/me', { signal: controller.signal })
      .then((me) => {
        if (!controller.signal.aborted) setUser(me)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        // With a 401, the client has logged out already. Otherwise, keep the token.
        if (error instanceof ApiError && error.status === 401) return
        setStartupError(error instanceof Error ? error.message : 'Something went wrong.')
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [startupAttempt])

  const retry = useCallback(() => {
    setStartupError(null)
    setLoading(true)
    setStartupAttempt((attempt) => attempt + 1)
  }, [])

  const login = useCallback(
    async (email: string, password: string) => {
      const token = await request<Token>('/auth/login', {
        method: 'POST',
        // The server's login form calls the email "username".
        body: new URLSearchParams({ username: email, password }),
        auth: false,
      })
      queryClient.clear()
      session.setToken(token.access_token)
      try {
        setUser(await request<User>('/auth/me'))
        setStartupError(null)
      } catch (error) {
        session.clear()
        throw error
      }
    },
    [queryClient],
  )

  const register = useCallback(
    async (email: string, password: string, inviteCode?: string) => {
      await request<User>('/auth/register', {
        method: 'POST',
        body: { email, password, invite_code: inviteCode || undefined },
        auth: false,
      })
      try {
        await login(email, password)
      } catch (error) {
        const reason = error instanceof Error ? error.message : ''
        throw new LoginAfterRegisterError(`Your account was created. ${reason}`.trim())
      }
    },
    [login],
  )

  const auth = useMemo<Auth>(
    () => ({ user, loading, startupError, retry, login, register, logout }),
    [user, loading, startupError, retry, login, register, logout],
  )
  return <AuthContext value={auth}>{children}</AuthContext>
}
