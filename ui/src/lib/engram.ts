// Engram (AILA-378 verification, AILA-396 evidence) as shown by the legacy console, ported as pure helpers.
// Engram is independent evidence only: nothing here publishes, and UARM still decides what it accepts.

export const FINDING_NAMES: Record<string, string> = {
  category: 'Category', title: 'Title', series: 'Series', season: 'Season', disc: 'Disc', episodes: 'Episodes', year: 'Year',
  edition: 'Edition', artist: 'Artist', album: 'Album', author: 'Author', book: 'Book', narrator: 'Narrator',
  performer: 'Performer', part: 'Part', ambiguous: 'Marked ambiguous',
}

/** Models fill unread fields with placeholders; those are not findings. */
export const informative = (value: unknown): boolean =>
  value !== undefined && value !== null && value !== false &&
  !(typeof value === 'string' && ['', 'n/a', 'unknown', 'null'].includes(value.trim().toLowerCase()))

export const shown = (value: unknown): string => (Array.isArray(value) ? value.join(', ') : String(value))

/* eslint-disable @typescript-eslint/no-explicit-any */
export type Evidence = Record<string, any>
type Fields = Record<string, unknown>

export interface EngramItem { value: unknown; tier: number }
export interface EngramEvidence {
  role?: string; strength?: string; confidence?: number | null; competitors?: unknown[]; reasons?: string[]
  details?: { vote_count?: number; target_votes?: number }
  identity?: Record<string, EngramItem | undefined>
  mapping?: number | null; proposal?: number | null
}
export interface Decision {
  confidence?: string; classification?: string; blockers?: string[]
  field_evidence?: {
    fields?: Fields; support?: Record<string, { strength: string; sources: string[] }>; conflicts?: Record<string, unknown>
    engram?: EngramEvidence | null; unresolved?: string[]; insufficient?: string[]
    overruled?: Record<string, { value: unknown; engine: string }[]>
  }
  engram_mapping_accepted?: unknown
}

const PRIMARY = ['primary', 'engine_1', undefined]
export const policyKeys = (facts: Evidence): string[] => Object.keys(facts).filter(k => k.startsWith('policy_source_')).sort()
export const firstPolicy = (facts: Evidence): Decision | null => { const key = policyKeys(facts)[0]; return key ? facts[key] : null }

export const engramCell = (item: EngramItem | undefined): string =>
  item ? `${shown(item.value)} (${item.tier >= 2 ? 'strong' : 'weak suggestion'})` : '—'

export interface Column { name: string; get: (key: string) => unknown }
export interface EvidenceModel {
  primary: Evidence | null; history: Evidence[]; columns: Column[]; keys: string[]
  engram: EngramEvidence | null; decision: NonNullable<Decision['field_evidence']>
}

/** Stage A/B, Engram, fallback and the accepted result, one column each (legacy `evidenceView`). */
export function evidenceModel(facts: Evidence, engines: Evidence[]): EvidenceModel {
  const primary = engines.find(e => PRIMARY.includes(e.engine)) ?? null
  const history = engines.filter(e => e !== primary)
  const decision = firstPolicy(facts)?.field_evidence ?? {}
  const engram = decision.engram ?? null
  const fallback = Object.keys(facts).filter(k => k.startsWith('third_source_')).map(k => facts[k])
    .find(f => f && f.status !== 'unavailable') ?? null
  const stages = primary?.stages ?? (primary ? { A: primary } : {})
  const columns: Column[] = []
  if (stages.A) columns.push({ name: `Stage A · ${String(primary?.model || 'primary').split(':')[0]} (photo only)`, get: k => stages.A.fields?.[k] })
  if (stages.B) columns.push({ name: 'Stage B · with OCR', get: k => stages.B.fields?.[k] })
  columns.push({ name: 'Engram (content)', get: k => engramCell(engram?.identity?.[k]) })
  if (fallback) columns.push({ name: `Fallback · ${fallback.model || ''}`, get: k => fallback.fields?.[k] ?? fallback.blind?.fields?.[k] })
  columns.push({
    name: 'Accepted by UARM',
    get: k => {
      const value = decision.fields?.[k]; const support = decision.support?.[k]
      if (decision.conflicts?.[k]) return 'CONTRADICTED'
      return informative(value) ? `${shown(value)}${support ? ` · ${support.strength} (${support.sources.join(', ')})` : ''}` : '—'
    },
  })
  const keys = Object.keys(FINDING_NAMES).filter(k => columns.some(c => { const v = c.get(k); return informative(v) && v !== '—' }))
  return { primary, history, columns, keys, engram, decision }
}

/** "confirmed: …· added: …" line for the Workflow E stage comparison; empty when there is no workflow. */
export function workflowLine(primary: Evidence | null): string | null {
  const workflow = primary?.workflow_e
  if (!workflow) return null
  const diff = ['confirmed', 'added', 'corrected', 'contradicted'].map(name => {
    const items = ((workflow[name] ?? []) as unknown[]).map(x => typeof x === 'string' ? x : `${(x as any).field} ${(x as any).stage_a}→${(x as any).stage_b}`)
    return items.length ? `${name}: ${items.join(', ')}` : null
  }).filter(Boolean)
  return `Workflow E${workflow.thinking ? ' (thinking on)' : ''}: stage B ${workflow.stage_b || 'not run'}` +
    (diff.length ? ` · ${diff.join(' · ')}` : '') + ' · one model, one vote'
}

export function engramLine(engram: EngramEvidence): string {
  const role = ({ both: 'identity and mapping evidence', identity: 'identity evidence only' } as Record<string, string>)[engram.role ?? ''] ?? 'no usable evidence'
  const details = engram.details ?? {}
  return `Engram: ${role} · ${engram.strength} · confidence ${engram.confidence ?? '—'} · chunk votes ` +
    `${details.vote_count ?? '—'}/${details.target_votes ?? '—'}` +
    (engram.competitors?.length ? ` · competing ${engram.competitors.join(', ')}` : ' · no competing episode') +
    (engram.reasons?.length ? ` · ${engram.reasons.join('; ')}` : '')
}

/** Per-source line in Source files; null when Engram gave neither mapping nor proposal. */
export function mappingLine(decision: Decision | undefined): string | null {
  const engram = decision?.field_evidence?.engram
  if (!engram || (engram.mapping == null && engram.proposal == null)) return null
  return engram.mapping != null && decision?.engram_mapping_accepted != null
    ? `Engram mapping accepted: episode ${engram.mapping} (confidence ${engram.confidence})`
    : `Engram proposal: episode ${engram.mapping ?? engram.proposal} — needs your review (${(engram.reasons ?? []).join('; ') || 'not accepted'})`
}

export interface Verdict { verdict: 'agree' | 'disagree' | string; code?: string; confidence?: number; reason?: string }
export function verdictView(v: Verdict | null | undefined): { text: string; tone: 'ok' | 'err' | 'muted' } | null {
  if (!v) return null
  const confidence = typeof v.confidence === 'number' ? ` ${Math.round(v.confidence * 100)}%` : ''
  if (v.verdict === 'agree') return { text: `Engram agrees (${v.code}${confidence})`, tone: 'ok' }
  if (v.verdict === 'disagree') return { text: `Engram disagrees: ${v.code}${confidence}`, tone: 'err' }
  return { text: `Engram: no match${v.reason ? ' — ' + v.reason : ''}`, tone: 'muted' }
}

export interface VerifyRecord { state?: string; finished_at?: string | null; error?: string | null }
const VERIFY_LABEL: Record<string, string> = {
  requested: 'queued', running: 'running — one playlist at a time', completed: 'finished', failed: 'failed', interrupted: 'interrupted',
}
export function verifyView(record: VerifyRecord | null | undefined, available: boolean) {
  const state = record?.state
  const text = state
    ? `Engram verification ${VERIFY_LABEL[state] ?? state}` +
      (record?.finished_at ? ` ${new Date(record.finished_at).toLocaleString()}` : '') + (record?.error ? ` — ${record.error}` : '') + '.'
    : ''
  return {
    text, bad: state === 'failed' || state === 'interrupted',
    notEnabled: !available && !state,
    canVerify: available && state !== 'requested' && state !== 'running',
    again: !!state,
  }
}

/** Deployment line used by the hardware card: the supervisor owns Engram, so unknown stays unknown. */
export const engramEnabledLabel = (enabled: boolean | null | undefined): string =>
  enabled === true ? 'Enabled' : enabled === false ? 'Disabled' : 'Unknown'

// ---- disc contents proposal (GET /api/disc-mapping) ----
export interface MappingRow {
  playlist: string; sources: number[]; duration_seconds?: number; title?: string; number?: number | null
  versions?: Record<string, string>; engram?: Verdict | null; kind?: string
}
export interface ScannedPlaylist { playlist: string; sources: number[]; duration_seconds: number }
export interface Confirmed { at: string; assignments: MappingRow[] }
export interface Proposal {
  status: string; note?: string; order_basis?: string
  disc?: { series?: string; season?: number | null; disc?: number | null }
  source?: { kind: string; reference_id: string; url?: string } | null
  rows: MappingRow[]; extra_rows?: { title: string; sources: number[] }[]
  playlists: ScannedPlaylist[]; scanned_playlists?: ScannedPlaylist[]
  versions: string[]; confirmed?: Confirmed | null
  engram?: VerifyRecord | null; engram_verify_available?: boolean
}

export interface Assignment { sources: number[]; title: string; number: number | null; versions: Record<string, string>; kind?: 'extra' }
export interface RowDraft { title: string; number: string; versions: Record<string, string> }

/** Same filter as the legacy form: rows without an episode title are not sent. */
export function buildAssignments(
  rows: MappingRow[], drafts: Record<string, RowDraft>,
  extras: { row: { title: string }; source: string }[],
): Assignment[] {
  const out: Assignment[] = rows.filter(r => drafts[r.playlist]?.title.trim()).map(r => {
    const d = drafts[r.playlist]!
    return { sources: r.sources, title: d.title.trim(), number: d.number ? Number(d.number) : null,
      versions: Object.fromEntries(r.sources.map(s => [String(s), d.versions[String(s)] ?? 'unverified'])) }
  })
  for (const { row, source } of extras) if (source) out.push({ kind: 'extra', sources: JSON.parse(source) as number[], title: row.title, number: null, versions: {} })
  return out
}
