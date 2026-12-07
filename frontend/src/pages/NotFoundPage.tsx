import { Link } from 'react-router-dom'

export default function NotFoundPage() {
  return (
    <main className="grid min-h-dvh place-content-center gap-4 p-6 text-center">
      <h1 className="text-2xl font-bold">Page not found</h1>
      <p>There is nothing at this address.</p>
      <p>
        <Link to="/" className="font-semibold text-accent underline">
          Go to your documents
        </Link>
      </p>
    </main>
  )
}
