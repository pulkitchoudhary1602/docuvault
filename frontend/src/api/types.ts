export interface User {
  id: string
  email: string
  role: string
  created_at: string
}

export interface RegistrationInfo {
  invite_code_required: boolean
}

export interface Token {
  access_token: string
  token_type: string
}

export type DocumentStatus = 'processing' | 'ready' | 'failed'

/** What the logged-in user may do with a document. */
export type Access = 'owner' | 'edit' | 'view'

// Not called Document, because that's the browser's name for the web page.
export interface DocumentRead {
  id: string
  filename: string
  content_type: string
  size_bytes: number
  status: DocumentStatus
  error_message: string | null
  page_count: number | null
  created_at: string
  updated_at: string
  access: Access
}

export interface SharedDocumentRead extends DocumentRead {
  owner_email: string
}

export interface Page<T> {
  items: T[]
  total: number
  limit: number
  offset: number
}

export interface DownloadUrl {
  url: string
  expires_in: number
}

export type SearchScope = 'all' | 'name' | 'content'
export type MatchedIn = 'name' | 'content'

export interface SearchHit {
  page_number: number
  score: number
  /** Escaped text with <mark> around the matches. Use parseHighlights() to show it. */
  snippet: string
}

export interface SearchDocument {
  document_id: string
  filename: string
  /** Like SearchHit.snippet: escaped, with <mark> around the matches. */
  filename_highlighted: string
  content_type: string
  access: Access
  status: DocumentStatus
  matched_in: MatchedIn[]
  /** The number of matching pages, 0 if only the name matches. */
  match_count: number
  best_score: number
  hits: SearchHit[]
}

export interface SearchResponse {
  query: string
  total: number
  limit: number
  offset: number
  results: SearchDocument[]
}

/** One entry of FastAPI's "detail" when the input is invalid (422). */
export interface ValidationIssue {
  loc: (string | number)[]
  msg: string
}

/** What a document's owner can let others do. */
export type Permission = Exclude<Access, 'owner'>

export interface Share {
  user_id: string
  email: string
  permission: Permission
  created_at: string
}

/** Whether anyone with the link can download a document. */
export interface DocumentLink {
  enabled: boolean
  token: string | null
}

/** What people without an account can see. */
export interface PublicDocument {
  filename: string
  content_type: string
  size_bytes: number
  created_at: string
}

/** Something that happened to one of the user's documents. */
export interface ActivityEvent {
  id: string
  created_at: string
  action: string
  document_id: string
  /** The document's name at the time. */
  filename: string
  /** Null if the system did it, or someone with a link. */
  actor_email: string | null
  target_email: string | null
  details: Record<string, unknown>
}
