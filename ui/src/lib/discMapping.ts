export interface Verdict {
  verdict: string
  confidence?: number | null
  code?: string
}
export interface Assignment {
  playlist: string
  sources: number[]
  number: number | null
  title: string
  versions: Record<string, string>
  duration_seconds?: number
  engram?: Verdict | null
  field_sources?: Record<string, string | null>
}
export interface DiscMapping {
  disc: { series: string | null; season: number | null; disc: number | null }
  rows: Assignment[]
  playlists: { playlist: string; sources: number[]; duration_seconds?: number }[]
  versions: string[]
  order_basis?: string
  note?: string
  confirmed?: { disc: DiscMapping['disc']; assignments: Assignment[] } | null
  engram?: { state?: string; error?: string } | null
  engram_verify_available: boolean
}

/** Saved human assignments always win over new automated verification results. */
export function initialAssignments(mapping: DiscMapping): Assignment[] {
  return mapping.playlists.map(group => {
    const saved = mapping.confirmed?.assignments.find(a => a.playlist === group.playlist)
    const suggested = mapping.rows.find(a => a.playlist === group.playlist)
    return { ...group, number: null, title: '', versions: {}, ...(saved ?? suggested) }
  })
}

export function verdictText(verdict?: Verdict | null): string {
  if (!verdict) return 'Engram not used'
  const label = verdict.verdict === 'agree' ? 'Engram agrees'
    : verdict.verdict === 'disagree' ? 'Engram disagrees' : 'Engram: no match'
  return label + (typeof verdict.confidence === 'number' ? ` · ${Math.round(verdict.confidence * 100)}%` : '')
}
