import type { Job } from './types'

const text = (value: unknown) => (Array.isArray(value) ? value.join(', ') : value === undefined || value === null ? '' : String(value))
const join = (parts: string[]) => parts.filter(Boolean).join(' · ')

export const CATEGORY_LABEL: Record<string, string> = { tv: 'TV', movie: 'Movie', music: 'Music', audiobook: 'Audiobook' }
export const categoryLabel = (job: Job | null) => (job?.category ? CATEGORY_LABEL[job.category] ?? 'Other' : job?.category_pending ? 'Unknown' : 'Unknown')

/** Only fields that exist are shown; nothing is invented. */
export function identity(job: Job): { title: string; subtitle: string } {
  const f = job.facts
  const n = (key: string, label: string) => (f[key] !== undefined ? `${label} ${text(f[key])}` : '')
  switch (job.category) {
    case 'tv': return { title: text(f.series) || fallback(job), subtitle: join([n('season', 'Season'), n('disc', 'Disc')]) }
    case 'movie': return { title: text(f.title) || fallback(job), subtitle: join([text(f.year), text(f.edition)]) }
    case 'music': return { title: text(f.album) || fallback(job), subtitle: join([text(f.artist), n('disc', 'Disc')]) }
    case 'audiobook': return { title: text(f.book) || fallback(job), subtitle: join([text(f.author), text(f.narrator), n('part', 'Part'), n('disc', 'Disc')]) }
    default: return { title: fallback(job), subtitle: '' }
  }
}
const fallback = (job: Job) => (job.active || job.category_pending ? 'Recognizing disc…' : 'Unknown disc')

export function parseEpisodes(value: string): number[] | null {
  const out = new Set<number>()
  for (const part of value.split(',').map(p => p.trim()).filter(Boolean)) {
    const range = /^(\d+)\s*-\s*(\d+)$/.exec(part)
    if (range) {
      const [a, b] = [Number(range[1]), Number(range[2])]
      if (b < a || b - a > 200) return null
      for (let i = a; i <= b; i++) out.add(i)
    } else if (/^\d+$/.test(part)) out.add(Number(part))
    else return null
  }
  return out.size ? [...out].sort((a, b) => a - b) : null
}

const NUMERIC = ['year', 'season', 'disc', 'part']
export function buildFacts(fields: string[], draft: Record<string, string>): { facts: Record<string, unknown>; error: string | null } {
  const facts: Record<string, unknown> = {}
  for (const name of fields) {
    const raw = (draft[name] ?? '').trim()
    if (!raw) continue
    if (NUMERIC.includes(name)) {
      if (!/^\d{1,4}$/.test(raw)) return { facts, error: `${name} must be a number` }
      facts[name] = Number(raw)
    } else if (name === 'episodes') {
      const episodes = parseEpisodes(raw)
      if (!episodes) return { facts, error: 'episodes: use numbers and ranges like 1-4, 6' }
      facts[name] = episodes
    } else facts[name] = raw
  }
  return { facts, error: null }
}

export const toDraft = (facts: Record<string, unknown>): Record<string, string> =>
  Object.fromEntries(Object.entries(facts).map(([k, v]) => [k, Array.isArray(v) ? v.join(', ') : String(v)]))
