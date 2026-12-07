import { Link, NavLink, Outlet } from 'react-router-dom'
import { useAuth } from '../auth/useAuth'
import UploadsProvider from '../documents/UploadsProvider'
import ConnectionIndicator from '../realtime/ConnectionIndicator'
import NotificationsProvider from '../realtime/NotificationsProvider'
import SearchBox from '../search/SearchBox'

export default function Layout() {
  const { user, logout } = useAuth()

  return (
    <NotificationsProvider>
      <UploadsProvider>
        <div className="min-h-dvh">
          <header className="border-b border-edge bg-white">
            <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-4 gap-y-3 px-4 py-3 sm:px-6">
              <Link to="/" className="text-xl font-bold tracking-tight">
                DocuVault
              </Link>
              <nav aria-label="Main">
                <NavLink
                  to="/activity"
                  className={({ isActive }) =>
                    `rounded px-1 font-semibold hover:underline ${isActive ? 'text-accent underline' : ''}`
                  }
                >
                  Activity
                </NavLink>
              </nav>
              {/* On narrow screens, the search box gets its own line. */}
              <div className="order-last w-full md:order-none md:ml-4 md:w-96">
                <SearchBox />
              </div>
              <span className="min-w-0 flex-1 truncate text-right text-muted" title={user?.email}>
                {user?.email}
              </span>
              <ConnectionIndicator />
              <button type="button" className="button-quiet shrink-0" onClick={logout}>
                Log out
              </button>
            </div>
          </header>
          <main className="mx-auto max-w-6xl px-4 py-8 sm:px-6">
            <Outlet />
          </main>
        </div>
      </UploadsProvider>
    </NotificationsProvider>
  )
}
