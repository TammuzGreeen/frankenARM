import { describe, expect, it } from 'vitest'
import { initialAssignments, verdictText, type DiscMapping } from './discMapping'

const mapping: DiscMapping = {
  disc: { series: 'Fixture', season: 1, disc: 1 },
  playlists: [{ playlist: '00000.mpls', sources: [0, 1] }, { playlist: '00001.mpls', sources: [2] }],
  rows: [{ playlist: '00000.mpls', sources: [0, 1], number: 7, title: 'Automated', versions: {} }],
  versions: ['unverified', 'enhanced', 'original'], engram_verify_available: false,
}

describe('disc workspace initialization', () => {
  it('groups angles, leaves unmatched playlists editable and never fabricates episode numbers', () => {
    const rows = initialAssignments(mapping)
    expect(rows).toHaveLength(2)
    expect(rows[0]!.sources).toEqual([0, 1])
    expect(rows[1]!.number).toBeNull()
    expect(rows[1]!.title).toBe('')
  })
  it('does not replace saved human assignments with new Engram results', () => {
    const human = { ...mapping.rows[0]!, number: 4, title: 'Human', versions: { '0': 'original' } }
    const rows = initialAssignments({ ...mapping, confirmed: { disc: mapping.disc, assignments: [human] } })
    expect(rows[0]).toMatchObject(human)
    expect(mapping.rows[0]!.number).toBe(7)
  })
  it('only shows confidence actually provided', () => {
    expect(verdictText({ verdict: 'agree', confidence: 0.8 })).toBe('Engram agrees · 80%')
    expect(verdictText({ verdict: 'disagree' })).toBe('Engram disagrees')
    expect(verdictText({ verdict: 'no_match', confidence: null })).toBe('Engram: no match')
    expect(verdictText()).toBe('Engram not used')
  })
})
