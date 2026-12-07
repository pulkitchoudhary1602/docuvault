export default function Skeleton({ label }: { label: string }) {
  return (
    <div role="status">
      <span className="sr-only">{label}</span>
      <div aria-hidden="true" className="animate-pulse space-y-3 motion-reduce:animate-none">
        {[0, 1, 2, 3].map((n) => (
          <div key={n} className="h-12 rounded bg-tab" />
        ))}
      </div>
    </div>
  )
}
