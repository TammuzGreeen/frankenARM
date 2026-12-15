import { describe, expect, it } from 'vitest'
import { buildSave, emptyField, fieldError } from './dataset'

describe('dataset payload', () => {
  it('unknown unless filled; media_type/franchise always unknown', () => {
    const p = buildSave('tv', { series: { ...emptyField(), value: ' Star Trek ' }, season: { ...emptyField(), value: '1', evidence: 'independent', reference: ' box ' } }, 'img1')
    expect(p.fields.series).toEqual({ status: 'validated', value: 'Star Trek', source: { kind: 'visible', image_id: 'img1' } })
    expect(p.fields.season).toEqual({ status: 'validated', value: 1, source: { kind: 'independent', reference: 'box' } })
    expect(p.fields.media_type).toEqual({ status: 'unknown', value: null, source: null })
    expect(p.fields.title?.status).toBe('unknown')
  })
  it('episode range and validation', () => {
    expect(fieldError('episode_range', { ...emptyField(), start: '5', end: '2' }, true)).toMatch(/First episode/)
    expect(fieldError('season', { ...emptyField(), value: '0' }, true)).toMatch(/positive/)
    expect(fieldError('series', { ...emptyField(), value: 'x', evidence: 'unknown' }, true)).toMatch(/visible/)
    expect(fieldError('series', { ...emptyField(), value: 'x', evidence: 'independent' }, true)).toMatch(/reference/)
    expect(fieldError('series', { ...emptyField(), value: 'x', evidence: 'independent' }, false)).toBe('')
  })
})
