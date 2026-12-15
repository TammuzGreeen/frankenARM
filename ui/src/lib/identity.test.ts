import { describe, expect, it } from 'vitest'
import { buildFacts, parseEpisodes } from './identity'

describe('correction payload', () => {
  it('parses episode ranges', () => expect(parseEpisodes('1-3, 5')).toEqual([1, 2, 3, 5]))
  it('rejects junk', () => expect(parseEpisodes('a')).toBeNull())
  it('types numbers and drops empty fields', () => {
    expect(buildFacts(['series', 'season', 'disc'], { series: ' Star Trek ', season: '1', disc: '' }))
      .toEqual({ facts: { series: 'Star Trek', season: 1 }, error: null })
  })
  it('reports invalid numbers', () => expect(buildFacts(['season'], { season: 'x' }).error).toMatch(/season/))
})
