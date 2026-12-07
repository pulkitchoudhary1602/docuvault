import { Navigate, Outlet, useLocation } from 'react-router-dom'
import LoadingScreen from '../components/LoadingScreen'
import { useAuth } from './useAuth'

export default function ProtectedRoute() {
  const { user, loading, startupError, retry, logout } = useAuth()
  const location = useLocation()

  if (loading) return <LoadingScreen />
  if (startupError) {
    return (
      <main className="grid min-h-dvh place-content-center gap-4 p-6 text-center">
        <p role="alert">{startupError}</p>
        <div className="flex justify-center gap-3">
          <button type="button" className="button-primary" onClick={retry}>
            Try again
          </button>
          <button type="button" className="button-quiet" onClick={logout}>
            Log out
          </button>
        </div>
      </main>
    )
  }
  // After logging in, the user comes back to this page.
  if (!user) return <Navigate to="/login" replace state={{ from: location }} />
  return <Outlet />
}
