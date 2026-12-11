import { useQuery } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router-dom'
import { request } from '../api/client'
import type { RegistrationInfo } from '../api/types'
import { LoginAfterRegisterError, useAuth } from '../auth/useAuth'
import AuthForm, { type AuthLocationState } from '../components/AuthForm'

export default function RegisterPage() {
  const { register } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()

  const { data: info } = useQuery({
    queryKey: ['registration'],
    queryFn: ({ signal }) => request<RegistrationInfo>('/auth/registration', { auth: false, signal }),
    staleTime: Infinity,
  })

  async function handleSubmit(email: string, password: string, inviteCode?: string) {
    try {
      await register(email, password, inviteCode)
    } catch (error) {
      if (!(error instanceof LoginAfterRegisterError)) throw error
      // Registering again would fail, so continue on the login page.
      const from = (location.state as AuthLocationState | null)?.from
      const state: AuthLocationState = { from, email, notice: error.message }
      navigate('/login', { replace: true, state })
    }
  }

  return (
    <AuthForm
      title="Create your account"
      submitLabel="Create account"
      submittingLabel="Creating account…"
      passwordHint="8 to 128 characters"
      passwordAutoComplete="new-password"
      askForInviteCode={info?.invite_code_required}
      onSubmit={handleSubmit}
    />
  )
}
