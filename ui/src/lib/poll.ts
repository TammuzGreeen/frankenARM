import { useEffect, useRef, useState } from 'react'

export interface Polled<T> { data: T | null; error: string | null; reachable: boolean; reload: () => void }

/** Poll an endpoint; a response older than one already applied is discarded. */
export function usePoll<T>(load: () => Promise<T>, intervalMs: number): Polled<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)
  const sequence = useRef(0)
  const applied = useRef(0)
  const loader = useRef(load)
  loader.current = load

  useEffect(() => {
    let stopped = false
    const run = async () => {
      if (document.hidden) return
      const mine = ++sequence.current
      try {
        const value = await loader.current()
        if (stopped || mine < applied.current) return
        applied.current = mine
        setData(value); setError(null)
      } catch (e) {
        if (stopped || mine < applied.current) return
        applied.current = mine
        setError(e instanceof Error ? e.message : String(e))
      }
    }
    void run()
    const timer = setInterval(run, intervalMs)
    const visible = () => { if (!document.hidden) void run() }
    document.addEventListener('visibilitychange', visible)
    return () => { stopped = true; clearInterval(timer); document.removeEventListener('visibilitychange', visible) }
  }, [intervalMs, tick])

  return { data, error, reachable: error === null, reload: () => setTick(t => t + 1) }
}
