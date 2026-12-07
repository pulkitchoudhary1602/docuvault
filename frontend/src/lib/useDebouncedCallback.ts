import { useCallback, useEffect, useMemo, useRef } from 'react'

/** run() calls the function after a pause. Calling run() again restarts the wait. */
export function useDebouncedCallback<Args extends unknown[]>(
  callback: (...args: Args) => void,
  delayMs: number,
) {
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined)
  const latest = useRef(callback)
  useEffect(() => {
    latest.current = callback
  })

  const cancel = useCallback(() => clearTimeout(timer.current), [])
  const run = useCallback(
    (...args: Args) => {
      clearTimeout(timer.current)
      timer.current = setTimeout(() => latest.current(...args), delayMs)
    },
    [delayMs],
  )
  useEffect(() => cancel, [cancel])

  return useMemo(() => ({ run, cancel }), [run, cancel])
}
