import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { ApiError } from './api/client'
import { AuthProvider } from './auth/AuthContext'
import ProtectedRoute from './auth/ProtectedRoute'
import Layout from './components/Layout'
import { ToastProvider } from './components/Toast'
import ActivityPage from './pages/ActivityPage'
import DocumentsPage from './pages/DocumentsPage'
import LoginPage from './pages/LoginPage'
import NotFoundPage from './pages/NotFoundPage'
import PublicLinkPage from './pages/PublicLinkPage'
import RegisterPage from './pages/RegisterPage'
import SearchPage from './pages/SearchPage'

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Trying again doesn't help if the request itself is the problem (4xx).
      retry: (failures, error) =>
        failures < 2 && !(error instanceof ApiError && error.status >= 400 && error.status < 500),
    },
  },
})

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <AuthProvider>
          <BrowserRouter>
            <Routes>
              {/* The keys make the form start empty when switching between the pages. */}
              <Route path="/login" element={<LoginPage key="login" />} />
              <Route path="/register" element={<RegisterPage key="register" />} />
              {/* For everyone, logged in or not */}
              <Route path="/s/:token" element={<PublicLinkPage />} />
              <Route element={<ProtectedRoute />}>
                <Route element={<Layout />}>
                  <Route path="/" element={<DocumentsPage />} />
                  <Route path="/activity" element={<ActivityPage />} />
                  <Route path="/search" element={<SearchPage />} />
                </Route>
              </Route>
              <Route path="*" element={<NotFoundPage />} />
            </Routes>
          </BrowserRouter>
        </AuthProvider>
      </ToastProvider>
    </QueryClientProvider>
  )
}
