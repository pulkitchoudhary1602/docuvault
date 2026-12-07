const TIPS: [string, string][] = [
  ['annual report', 'Both words'],
  ['"annual report"', 'This exact phrase'],
  ['invoice OR receipt', 'Either word (only in contents)'],
  ['invoice -draft', 'The first word but not the second'],
]

export default function SearchTips({ defaultOpen = false }: { defaultOpen?: boolean }) {
  return (
    <details open={defaultOpen} className="rounded-lg border border-edge bg-white px-4 py-3">
      <summary className="cursor-pointer rounded font-semibold">Search tips</summary>
      <dl className="mt-3 grid gap-x-6 gap-y-1 sm:grid-cols-[max-content_1fr]">
        {TIPS.map(([example, meaning]) => (
          <div key={example} className="contents">
            <dt className="font-semibold">{example}</dt>
            <dd className="text-muted">{meaning}</dd>
          </div>
        ))}
      </dl>
      <ul className="mt-3 max-w-prose list-disc space-y-1 pl-5">
        <li>In names, parts of words count too: “mark” finds “sem-marksheet.pdf”.</li>
        <li>In contents, all the words have to be on the same page.</li>
        <li>Upper and lower case make no difference.</li>
      </ul>
    </details>
  )
}
