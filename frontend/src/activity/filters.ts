import type { ActivityQuery } from '../api/activity'

export const ACTIVITY_PAGE_SIZE = 20

export const GROUPS = {
  edits: {
    label: 'Uploads and edits',
    actions: ['document.uploaded', 'document.renamed', 'document.deleted'],
  },
  sharing: {
    label: 'Sharing',
    actions: ['share.added', 'share.changed', 'share.removed', 'share.left'],
  },
  links: { label: 'Links', actions: ['link.enabled', 'link.regenerated', 'link.disabled'] },
  downloads: {
    label: 'Downloads and views',
    actions: ['document.downloaded', 'link.downloaded', 'document.viewed', 'link.viewed'],
  },
  processing: { label: 'Processing', actions: ['document.processed', 'document.failed'] },
}

export type Group = keyof typeof GROUPS

export interface ActivityFilters {
  document: string // '' for all
  group: Group | ''
  /** Days like "2026-01-31", in the user's time zone. Both are included. '' for any. */
  from: string
  to: string
  /** The first one is 1. */
  page: number
}

const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

/** Returns the start of a day, or null if there's no such day. */
function parseDay(day: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day)
  if (!match) return null
  const [year, month, date] = match.slice(1).map(Number)
  if (year < 1970 || year > 2999) return null
  const result = new Date(year, month - 1, date)
  // Otherwise February 31 would become March 3.
  return result.getMonth() === month - 1 && result.getDate() === date ? result : null
}

export function isDay(day: string): boolean {
  return parseDay(day) !== null
}

/** Read the filters from the URL, which anyone may have edited. */
export function readFilters(params: URLSearchParams): ActivityFilters {
  const read = (name: string, isValid: (value: string) => boolean) => {
    const value = params.get(name) ?? ''
    return isValid(value) ? value : ''
  }
  return {
    document: read('document', (value) => UUID.test(value)),
    group: read('type', (value) => Object.hasOwn(GROUPS, value)) as Group | '',
    from: read('from', isDay),
    to: read('to', isDay),
    page: Number(read('page', (value) => /^[1-9]\d{0,5}$/.test(value)) || 1),
  }
}

export function activityUrl({
  document = '',
  group = '',
  from = '',
  to = '',
  page = 1,
}: Partial<ActivityFilters>): string {
  const params = new URLSearchParams()
  if (document) params.set('document', document)
  if (group) params.set('type', group)
  if (from) params.set('from', from)
  if (to) params.set('to', to)
  if (page > 1) params.set('page', String(page))
  return params.size > 0 ? `/activity?${params}` : '/activity'
}

/** What to ask the server for. */
export function toQuery({ document, group, from, to, page }: ActivityFilters): ActivityQuery {
  const since = parseDay(from)
  const until = parseDay(to)
  until?.setDate(until.getDate() + 1) // the end of that day
  return {
    documentId: document || undefined,
    actions: group ? GROUPS[group].actions : [],
    since: since?.toISOString(),
    until: until?.toISOString(),
    limit: ACTIVITY_PAGE_SIZE,
    offset: (page - 1) * ACTIVITY_PAGE_SIZE,
  }
}
