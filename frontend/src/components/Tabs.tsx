import { useRef, type KeyboardEvent, type ReactNode } from 'react'

interface Props<T extends string> {
  label: string
  tabs: { id: T; label: string }[]
  selected: T
  onSelect: (id: T) => void
  children: ReactNode
}

/** A folder with a tab for each view. Arrow keys switch between the tabs. */
export default function Tabs<T extends string>(props: Props<T>) {
  const buttons = useRef(new Map<T, HTMLButtonElement>())

  function handleKeyDown(event: KeyboardEvent) {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key]
    if (!step) return
    event.preventDefault()
    const index = props.tabs.findIndex((tab) => tab.id === props.selected)
    const next = props.tabs[(index + step + props.tabs.length) % props.tabs.length]
    props.onSelect(next.id)
    buttons.current.get(next.id)?.focus()
  }

  return (
    <>
      <div
        role="tablist"
        aria-label={props.label}
        className="flex gap-1 pl-4"
        onKeyDown={handleKeyDown}
      >
        {props.tabs.map((tab) => {
          const isSelected = tab.id === props.selected
          return (
            <button
              key={tab.id}
              ref={(element) => {
                if (element) buttons.current.set(tab.id, element)
              }}
              type="button"
              role="tab"
              id={`tab-${tab.id}`}
              aria-selected={isSelected}
              aria-controls="tab-panel"
              tabIndex={isSelected ? 0 : -1}
              className={`relative -mb-px cursor-pointer rounded-t-lg border border-edge px-4 py-2 font-semibold ${
                isSelected ? 'border-b-white bg-white' : 'bg-tab text-muted hover:text-ink'
              }`}
              onClick={() => props.onSelect(tab.id)}
            >
              {tab.label}
            </button>
          )
        })}
      </div>
      <div
        role="tabpanel"
        id="tab-panel"
        aria-labelledby={`tab-${props.selected}`}
        className="rounded-lg border border-edge bg-white p-4 sm:p-6"
      >
        {props.children}
      </div>
    </>
  )
}
