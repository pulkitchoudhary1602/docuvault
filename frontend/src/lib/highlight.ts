export interface Segment {
  text: string
  highlighted: boolean
}

const ENTITIES: Record<string, string> = {
  '&amp;': '&',
  '&lt;': '<',
  '&gt;': '>',
  '&quot;': '"',
  '&#39;': "'",
  '&#x27;': "'", // what Python's html.escape() really writes for it
}

/**
 * Turn a search snippet into pieces of plain text, to show without innerHTML.
 *
 * Only <mark> and </mark> mean anything. Other tags are just text.
 */
export function parseHighlights(snippet: string): Segment[] {
  const segments: Segment[] = []
  let highlighted = false
  // The parentheses make split() keep the tags. Decoding comes after splitting, so that
  // an escaped tag in the document can't become a real one.
  for (const part of snippet.split(/(<\/?mark>)/)) {
    if (part === '<mark>') highlighted = true
    else if (part === '</mark>') highlighted = false
    else if (part) {
      const text = decodeEntities(part)
      const previous = segments.at(-1)
      if (previous?.highlighted === highlighted) previous.text += text
      else segments.push({ text, highlighted })
    }
  }
  return segments
}

function decodeEntities(text: string): string {
  // Everything at once, so that "&amp;lt;" becomes "&lt;" and not "<".
  return text.replace(/&(?:amp|lt|gt|quot|#39|#x27);/g, (entity) => ENTITIES[entity])
}
