import Highlighted from './Highlighted'

export default function Snippet({ text }: { text: string }) {
  return (
    <p className="max-w-prose wrap-anywhere">
      <Highlighted text={text} />
    </p>
  )
}
