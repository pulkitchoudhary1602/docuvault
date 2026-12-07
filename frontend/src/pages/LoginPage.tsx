import { useAuth } from '../auth/useAuth'
import AuthForm from '../components/AuthForm'

export default function LoginPage() {
  const { login } = useAuth()

  return (
    <AuthForm
      title="Log in to your documents"
      submitLabel="Log in"
      submittingLabel="Logging in…"
      passwordAutoComplete="current-password"
      onSubmit={login}
    />
  )
}
