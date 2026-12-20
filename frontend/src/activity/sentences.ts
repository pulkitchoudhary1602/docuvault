import type { ActivityEvent } from '../api/types'

/** Say what happened, for example "You uploaded report.pdf". Show it as text only. */
export function describeEvent(event: ActivityEvent, myEmail: string | undefined): string {
  const { filename, details } = event
  const person = (email: string | null, me: string, unknown: string) => {
    if (!email) return unknown
    return email.toLowerCase() === myEmail?.toLowerCase() ? me : email
  }
  const actor = person(event.actor_email, 'You', 'Someone')
  const target = person(event.target_email, 'you', 'someone')

  switch (event.action) {
    case 'document.uploaded':
      return `${actor} uploaded ${filename}`
    case 'document.renamed': {
      const { old_name, new_name } = details
      return typeof old_name === 'string' && typeof new_name === 'string'
        ? `${actor} renamed ${old_name} to ${new_name}`
        : `${actor} renamed ${filename}`
    }
    case 'document.deleted':
      return `${actor} deleted ${filename}`
    case 'document.downloaded':
      return `${actor} downloaded ${filename}`
    case 'document.viewed':
      return `${actor} viewed ${filename}`
    case 'document.processed':
      return `${filename} finished processing`
    case 'document.failed':
      return `${filename} could not be processed`
    case 'share.added': {
      const access = accessText(details.permission)
      return `${actor} shared ${filename} with ${target}${access && ` (${access})`}`
    }
    case 'share.changed': {
      const access = accessText(details.new_permission)
      return access
        ? `${actor} changed ${target} to ${access} on ${filename}`
        : `${actor} changed the access of ${target} on ${filename}`
    }
    case 'share.removed':
      return `${actor} removed ${target} from ${filename}`
    case 'share.left':
      return `${actor} left ${filename}`
    case 'link.enabled':
      return `${actor} turned on link sharing for ${filename}`
    case 'link.regenerated':
      return `${actor} created a new link for ${filename}`
    case 'link.disabled':
      return `${actor} turned off the link for ${filename}`
    case 'link.downloaded':
      return `${actor} downloaded ${filename} using the link`
    case 'link.viewed':
      return `${actor} viewed ${filename} using the link`
    default: // the server may be newer than this page
      return `Something happened to ${filename}`
  }
}

function accessText(permission: unknown): string {
  return permission === 'view' || permission === 'edit' ? `can ${permission}` : ''
}
