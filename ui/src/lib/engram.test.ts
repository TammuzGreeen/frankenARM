import { describe, expect, it } from 'vitest'
import { buildAssignments, engramCell, engramEnabledLabel, engramLine, evidenceModel, mappingLine, verdictView, verifyView, workflowLine } from './engram'

const facts = {
  policy_source_1: { field_evidence: {
    fields: { series: 'Star Trek', season: 1 }, support: { series: { strength: 'strong', sources: ['engram', 'vision'] } }, conflicts: { season: {} },
    engram: { role: 'both', strength: 'strong', confidence: 0.9, details: { vote_count: 3, target_votes: 4 }, competitors: [], reasons: [],
      identity: { series: { value: 'Star Trek', tier: 2 }, title: { value: 'X', tier: 1 } }, mapping: 5 },
    unresolved: ['season'], overruled: { title: [{ value: 'Y', engine: 'engine_2' }] },
  }, engram_mapping_accepted: true },
  third_source_1: { status: 'ok', model: 'big:1', fields: { series: 'Star Trek TOS' } },
}
const engines = [
  { engine: 'primary', model: 'qwen:7b', fields: {}, stages: { A: { fields: { series: 'Star Trek', year: 'unknown' } }, B: { fields: { season: 1 } } },
    workflow_e: { thinking: true, stage_b: 'ran', confirmed: ['series'], corrected: [{ field: 'season', stage_a: 2, stage_b: 1 }] } },
  { engine: 'engine_2', model: 'old:1', fields: {} },
]

describe('evidenceModel', () => {
  const m = evidenceModel(facts, engines)
  it('separates the primary engine from audit-only history', () => {
    expect(m.primary?.model).toBe('qwen:7b'); expect(m.history).toHaveLength(1)
  })
  it('builds stage, Engram, fallback and accepted columns', () => {
    expect(m.columns.map(c => c.name)).toEqual(['Stage A · qwen (photo only)', 'Stage B · with OCR', 'Engram (content)', 'Fallback · big:1', 'Accepted by UARM'])
  })
  it('lists only fields some column informs, and marks contradictions', () => {
    expect(m.keys).toContain('series'); expect(m.keys).toContain('season'); expect(m.keys).not.toContain('year')
    const accepted = m.columns.at(-1)!
    expect(accepted.get('series')).toBe('Star Trek · strong (engram, vision)'); expect(accepted.get('season')).toBe('CONTRADICTED')
  })
  it('rates Engram tiers', () => {
    expect(engramCell({ value: 'a', tier: 2 })).toBe('a (strong)'); expect(engramCell({ value: 'a', tier: 1 })).toBe('a (weak suggestion)'); expect(engramCell(undefined)).toBe('—')
  })
})

describe('text', () => {
  it('summarises workflow E', () => {
    expect(workflowLine(engines[0]!)).toBe('Workflow E (thinking on): stage B ran · confirmed: series · corrected: season 2→1 · one model, one vote')
    expect(workflowLine(null)).toBeNull()
  })
  it('describes Engram evidence', () => {
    expect(engramLine(facts.policy_source_1.field_evidence.engram)).toBe('Engram: identity and mapping evidence · strong · confidence 0.9 · chunk votes 3/4 · no competing episode')
  })
  it('distinguishes accepted mapping from a proposal needing review', () => {
    expect(mappingLine(facts.policy_source_1 as never)).toBe('Engram mapping accepted: episode 5 (confidence 0.9)')
    expect(mappingLine({ field_evidence: { engram: { proposal: 7, reasons: ['weak'] } } })).toBe('Engram proposal: episode 7 — needs your review (weak)')
    expect(mappingLine({ field_evidence: { engram: { role: 'identity' } } })).toBeNull()
  })
  it('renders verdicts', () => {
    expect(verdictView({ verdict: 'agree', code: 'E05', confidence: 0.91 })).toEqual({ text: 'Engram agrees (E05 91%)', tone: 'ok' })
    expect(verdictView({ verdict: 'disagree', code: 'E06' })).toEqual({ text: 'Engram disagrees: E06', tone: 'err' })
    expect(verdictView({ verdict: 'none', reason: 'no chunks' })?.text).toBe('Engram: no match — no chunks'); expect(verdictView(null)).toBeNull()
  })
  it('reports verification state and when it can be requested', () => {
    expect(verifyView(null, false)).toMatchObject({ notEnabled: true, canVerify: false })
    expect(verifyView(null, true)).toMatchObject({ canVerify: true, again: false })
    expect(verifyView({ state: 'running' }, true)).toMatchObject({ canVerify: false, text: 'Engram verification running — one playlist at a time.' })
    expect(verifyView({ state: 'failed', error: 'boom' }, true)).toMatchObject({ bad: true, canVerify: true, again: true })
  })
  it('labels the deployment flag', () => {
    expect([true, false, null, undefined].map(engramEnabledLabel)).toEqual(['Enabled', 'Disabled', 'Unknown', 'Unknown'])
  })
})

describe('buildAssignments', () => {
  it('skips untitled rows and adds assigned extras only', () => {
    const rows = [{ playlist: '00001', sources: [1, 2] }, { playlist: '00002', sources: [3] }]
    const out = buildAssignments(rows, {
      '00001': { title: ' Pilot ', number: '1', versions: { '1': 'theatrical' } }, '00002': { title: '', number: '', versions: {} },
    }, [{ row: { title: 'Gag' }, source: '[4]' }, { row: { title: 'Skip' }, source: '' }])
    expect(out).toEqual([
      { sources: [1, 2], title: 'Pilot', number: 1, versions: { '1': 'theatrical', '2': 'unverified' } },
      { kind: 'extra', sources: [4], title: 'Gag', number: null, versions: {} },
    ])
  })
})
