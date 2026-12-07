export function openInNewTab(url: string) {
  // Never open something like "javascript:...".
  if (!/^https?:\/\//i.test(url)) throw new Error('The download link is invalid.')
  const link = document.createElement('a')
  link.href = url
  link.target = '_blank'
  link.rel = 'noopener noreferrer'
  link.click()
}
