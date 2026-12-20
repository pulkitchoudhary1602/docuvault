// Keep these the same as on the server (MAX_UPLOAD_MB and ALLOWED_TYPES).
export const MAX_UPLOAD_MB = 20
const TYPE_NAMES: Record<string, string> = { '.pdf': 'PDF', '.txt': 'Text', '.docx': 'Word' }
export const ALLOWED_EXTENSIONS = Object.keys(TYPE_NAMES)

/** Split "report.v2.pdf" into "report.v2" and ".pdf". */
export function splitFilename(filename: string): { stem: string; extension: string } {
  const dot = filename.lastIndexOf('.')
  if (dot <= 0) return { stem: filename, extension: '' }
  return { stem: filename.slice(0, dot), extension: filename.slice(dot) }
}

export function hasAllowedExtension(filename: string): boolean {
  return ALLOWED_EXTENSIONS.includes(splitFilename(filename).extension.toLowerCase())
}

// Keep the same as INLINE_CONTENT_TYPES on the server, which refuses other types (415).
export const VIEWABLE_CONTENT_TYPES = ['application/pdf', 'text/plain']

/** Whether the browser can show the file, instead of downloading it. */
export function canView(contentType: string): boolean {
  return VIEWABLE_CONTENT_TYPES.includes(contentType.split(';')[0].trim().toLowerCase())
}

export function fileTypeName(filename: string): string {
  const { extension } = splitFilename(filename)
  return TYPE_NAMES[extension.toLowerCase()] ?? extension.slice(1).toUpperCase()
}

/** Returns what's wrong with a file, or null if it can be uploaded. */
export function validateUpload(file: Pick<File, 'name' | 'size'>): string | null {
  if (!hasAllowedExtension(file.name)) return 'Only PDF, TXT and DOCX files can be uploaded.'
  if (file.size === 0) return 'This file is empty.'
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
    return `This file is larger than ${MAX_UPLOAD_MB} MB.`
  }
  return null
}
