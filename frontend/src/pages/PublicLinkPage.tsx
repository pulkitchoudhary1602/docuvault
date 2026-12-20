import { useMutation, useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { useParams } from 'react-router-dom'
import { ApiError } from '../api/client'
import { getPublicDocument, getPublicDownloadUrl } from '../api/links'
import type { PublicDocument } from '../api/types'
import { canView, fileTypeName } from '../lib/files'
import { formatBytes, formatFullDate } from '../lib/format'
import { openInNewTab } from '../lib/openInNewTab'

/** What someone sees who opens an "anyone with the link" link. They may have no account. */
export default function PublicLinkPage() {
  const { token = '' } = useParams()
  return (
    <main className="flex min-h-dvh flex-col items-center px-4 py-10 sm:justify-center">
      {/* Don't tell other websites our address: it has the token. React puts this in <head>. */}
      <meta name="referrer" content="no-referrer" />
      <div className="w-full max-w-md">
        <p className="mb-8 text-center text-3xl font-bold tracking-tight">DocuVault</p>
        <div className="rounded-lg border border-edge bg-white p-6 sm:p-8">
          <LinkedDocument key={token} token={token} />
        </div>
      </div>
    </main>
  )
}

function hasStatus(error: unknown, status: number): boolean {
  return error instanceof ApiError && error.status === status
}

function errorMessage(error: unknown, fallback: string): string {
  return hasStatus(error, 429) ? 'Too many requests, try again in a moment.' : fallback
}

function LinkedDocument({ token }: { token: string }) {
  const { data, error, isFetching, refetch } = useQuery({
    queryKey: ['public-link', token],
    queryFn: ({ signal }) => getPublicDocument(token, signal),
    refetchOnWindowFocus: false, // would use up the rate limit
    gcTime: 0, // forget it when leaving the page
  })
  const download = useMutation({
    mutationFn: async () => {
      const { url } = await getPublicDownloadUrl(token)
      openInNewTab(url)
    },
  })
  const view = useMutation({
    mutationFn: async () => {
      const { url } = await getPublicDownloadUrl(token, { inline: true })
      openInNewTab(url)
    },
  })

  // It may also be turned off after the page was loaded.
  if (hasStatus(error, 404) || hasStatus(download.error, 404) || hasStatus(view.error, 404)) {
    return (
      <Message title="This link is not available">
        It may have been turned off or replaced. Ask the person who sent it for a new one.
      </Message>
    )
  }
  if (data) {
    return (
      <Details
        document={data}
        downloading={download.isPending}
        viewing={view.isPending}
        error={
          (download.error &&
            errorMessage(download.error, 'Couldn’t start the download. Try again.')) ||
          (view.error && errorMessage(view.error, 'Couldn’t open the document. Try again.'))
        }
        onDownload={() => {
          view.reset()
          download.mutate()
        }}
        onView={() => {
          download.reset()
          view.mutate()
        }}
      />
    )
  }
  if (error) {
    return (
      <>
        <Message title="Couldn’t open the link">
          {errorMessage(error, 'Something went wrong. Check your connection and try again.')}
        </Message>
        <button
          type="button"
          className="button-quiet mt-5"
          disabled={isFetching}
          onClick={() => void refetch()}
        >
          Retry
        </button>
      </>
    )
  }
  return (
    <p role="status" className="text-muted">
      Loading…
    </p>
  )
}

function Message({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div role="alert">
      <h1 className="mb-2 text-xl font-bold">{title}</h1>
      <p>{children}</p>
    </div>
  )
}

interface DetailsProps {
  document: PublicDocument
  downloading: boolean
  viewing: boolean
  error: string | null
  onDownload: () => void
  onView: () => void
}

function Details({ document, downloading, viewing, error, onDownload, onView }: DetailsProps) {
  return (
    <>
      <h1 className="mb-4 text-xl font-bold wrap-anywhere">{document.filename}</h1>
      <dl className="mb-6 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        <dt className="text-muted">Type</dt>
        <dd>{fileTypeName(document.filename)}</dd>
        <dt className="text-muted">Size</dt>
        <dd>{formatBytes(document.size_bytes)}</dd>
        <dt className="text-muted">Added</dt>
        <dd>
          <time dateTime={document.created_at}>{formatFullDate(document.created_at)}</time>
        </dd>
      </dl>
      <button
        type="button"
        className="button-primary w-full"
        disabled={downloading}
        onClick={onDownload}
      >
        Download
      </button>
      {canView(document.content_type) && (
        <button
          type="button"
          className="button-quiet mt-3 w-full"
          disabled={viewing}
          onClick={onView}
        >
          View
        </button>
      )}
      {error && (
        <p role="alert" className="mt-3 text-danger">
          {error}
        </p>
      )}
    </>
  )
}
