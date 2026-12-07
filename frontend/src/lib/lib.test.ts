import { describe, expect, it } from 'vitest'
import { fileTypeName, MAX_UPLOAD_MB, splitFilename, validateUpload } from './files'
import { formatBytes, formatRelativeTime } from './format'

describe('formatBytes', () => {
  it.each([
    [0, '0 B'],
    [1023, '1023 B'],
    [1024, '1 KB'],
    [1536, '1.5 KB'],
    [1024 * 1024 - 1, '1 MB'],
    [20 * 1024 * 1024, '20 MB'],
    [3 * 1024 ** 3, '3 GB'],
  ])('%d is %s', (bytes, expected) => {
    expect(formatBytes(bytes)).toBe(expected)
  })
})

describe('formatRelativeTime', () => {
  const now = new Date('2026-06-15T12:00:00Z')

  it.each([
    ['2026-06-15T11:59:30Z', 'just now'],
    ['2026-06-15T12:00:30Z', 'just now'], // the server's clock is ahead
    ['2026-06-15T11:59:00Z', '1 minute ago'],
    ['2026-06-15T11:00:01Z', '59 minutes ago'],
    ['2026-06-15T09:00:00Z', '3 hours ago'],
    ['2026-06-14T12:00:00Z', 'yesterday'],
    ['2026-06-10T12:00:00Z', '5 days ago'],
    ['2026-06-01T12:00:00Z', '2 weeks ago'],
    ['2026-03-15T12:00:00Z', '3 months ago'],
    ['2024-06-01T12:00:00Z', '2 years ago'],
  ])('%s is %s', (date, expected) => {
    expect(formatRelativeTime(date, now)).toBe(expected)
  })
})

describe('validateUpload', () => {
  const limit = MAX_UPLOAD_MB * 1024 * 1024

  it.each(['a.pdf', 'a.txt', 'a.docx', 'A.PDF', 'a.b.pdf'])('accepts %s', (name) => {
    expect(validateUpload({ name, size: 1 })).toBeNull()
  })

  it.each(['a.exe', 'a.pdf.exe', 'pdf', '.pdf', 'a.'])('rejects the type of %s', (name) => {
    expect(validateUpload({ name, size: 1 })).toMatch(/only pdf/i)
  })

  it('checks the size', () => {
    expect(validateUpload({ name: 'a.pdf', size: limit })).toBeNull()
    expect(validateUpload({ name: 'a.pdf', size: limit + 1 })).toMatch(/larger than 20 MB/)
  })

  it('rejects empty files', () => {
    expect(validateUpload({ name: 'a.pdf', size: 0 })).toMatch(/empty/)
  })
})

it('splits filenames', () => {
  expect(splitFilename('report.v2.pdf')).toEqual({ stem: 'report.v2', extension: '.pdf' })
  expect(splitFilename('README')).toEqual({ stem: 'README', extension: '' })
  expect(fileTypeName('a.DOCX')).toBe('Word')
})
