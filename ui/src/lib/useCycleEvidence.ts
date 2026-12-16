import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { Evidence } from './engram'

/** The cycle's full evidence record (Workflow E stages, Engram, disc contents), refetched when `stamp` changes. */
export function useCycleEvidence(id: string, stamp: string) {
  const [evidence, setEvidence] = useState<Evidence | null>(null)
  const [nonce, setNonce] = useState(0)
  useEffect(() => {
    let live = true
    api<{ evidence?: Evidence }>(`/api/cycles/${id}`)
      .then(r => { if (live) setEvidence(r.evidence ?? null) })
      .catch(() => { if (live) setEvidence(null) })
    return () => { live = false }
  }, [id, stamp, nonce])
  const reload = useCallback(() => setNonce(n => n + 1), [])
  return { evidence, reload }
}
