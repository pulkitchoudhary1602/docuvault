import type { DocumentStatus, SearchDocument } from '../api/types'
import { AccessBadge, StatusBadge } from '../documents/badges'
import { useDownloadDocument, useViewDocument } from '../documents/queries'
import { canView, fileTypeName } from '../lib/files'
import Highlighted from './Highlighted'
import MatchBadges from './MatchBadges'
import Snippet from './Snippet'

const STATUS_NOTES: Partial<Record<DocumentStatus, string>> = {
  processing: 'Its contents can’t be searched yet.',
  failed: 'Its contents couldn’t be read, so only its name can be searched.',
}

export default function SearchResult({ result }: { result: SearchDocument }) {
  const download = useDownloadDocument()
  const viewFile = useViewDocument()
  const { document_id: id, filename, match_count: count } = result

  return (
    <li className="rounded-lg border border-edge bg-white p-4 sm:p-6">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <h2 className="min-w-0 text-lg font-bold wrap-anywhere">
          <Highlighted text={result.filename_highlighted} />
        </h2>
        <div className="ml-auto flex gap-x-2">
          {canView(result.content_type) && (
            <button
              type="button"
              className="button-link"
              aria-label={`View ${filename}`}
              disabled={viewFile.isPending}
              onClick={() => viewFile.mutate({ id, filename })}
            >
              View
            </button>
          )}
          <button
            type="button"
            className="button-link"
            aria-label={`Download ${filename}`}
            disabled={download.isPending}
            onClick={() => download.mutate({ id, filename })}
          >
            Download
          </button>
        </div>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-muted">
        <span>{fileTypeName(filename)}</span>
        {count > 0 && (
          <span>
            {count} matching {count === 1 ? 'page' : 'pages'}
          </span>
        )}
        <AccessBadge access={result.access} />
        <StatusBadge status={result.status} error_message={null} />
        <MatchBadges matchedIn={result.matched_in} />
      </div>
      {result.hits.length > 0 ? (
        <ul className="mt-4 space-y-3">
          {result.hits.map((hit) => (
            <li key={hit.page_number} className="sm:flex sm:gap-4">
              <p className="shrink-0 font-semibold sm:w-20">Page {hit.page_number}</p>
              <Snippet text={hit.snippet} />
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-4">Matched by name</p>
      )}
      {STATUS_NOTES[result.status] && (
        <p className="mt-2 text-muted">{STATUS_NOTES[result.status]}</p>
      )}
    </li>
  )
}
