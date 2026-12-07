import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import Snippet from '../search/Snippet'
import { parseHighlights } from './highlight'

const plain = (text: string) => ({ text, highlighted: false })
const marked = (text: string) => ({ text, highlighted: true })

describe('parseHighlights', () => {
  it.each([
    ['nothing', '', []],
    ['plain text', 'hello', [plain('hello')]],
    ['one match', 'a <mark>b</mark> c', [plain('a '), marked('b'), plain(' c')]],
    ['several matches', '<mark>a</mark> <mark>b</mark>', [marked('a'), plain(' '), marked('b')]],
    ['all entities', '&amp; &lt; &gt; &quot; &#39; &#x27;', [plain('& < > " \' \'')]],
    ['entities in a match', '<mark>a&amp;b</mark>', [marked('a&b')]],
    ['entities only once', '&amp;lt; &amp;amp;', [plain('&lt; &amp;')]],
    ['no other entities', '&copy; &#60; &', [plain('&copy; &#60; &')]],
    ['escaped tags', '&lt;mark&gt;a&lt;/mark&gt;', [plain('<mark>a</mark>')]],
    ['other tags', '<b>x</b> <MARK> <mark class="y">', [plain('<b>x</b> <MARK> <mark class="y">')]],
    ['a missing end', 'a <mark>b', [plain('a '), marked('b')]],
    ['a missing start', 'a</mark> b', [plain('a b')]],
    ['nested tags', '<mark>a<mark>b</mark>c</mark>d', [marked('ab'), plain('cd')]],
    ['empty matches', '<mark></mark>', []],
  ])('handles %s', (_name, snippet, expected) => {
    expect(parseHighlights(snippet)).toEqual(expected)
  })
})

it.each([
  '<script>alert(1)</script>',
  '&lt;script&gt;alert(1)&lt;/script&gt;',
  '<scr<mark>ipt>alert(1)</scr</mark>ipt>',
])('shows %s as text', (snippet) => {
  const { container } = render(<Snippet text={snippet} />)

  expect(container).toHaveTextContent('<script>alert(1)</script>')
  expect(container.querySelector('script')).toBeNull()
})
