// Payload rules for the physical-disc dataset (mirrors the existing console exactly).
export type Evidence = 'visible' | 'independent' | 'unknown'
export interface FieldState { value: string; start: string; end: string; evidence: Evidence; reference: string; snapshot: string }
export type Entry = { status: 'unknown'; value: null; source: null } | { status: 'validated'; value: unknown; source: { kind: 'visible'; image_id: string | undefined } | { kind: 'independent'; reference: string } }

export const emptyField = (): FieldState => ({ value: '', start: '', end: '', evidence: 'visible', reference: '', snapshot: '' })
export const TRUTH = ['media_type', 'title', 'franchise', 'series', 'season', 'disc_number', 'episode_range', 'edition']
export const EXTRA = ['release_year', 'artist', 'album', 'track_count', 'track_number', 'track_title', 'book_title', 'author']
export const VISIBLE: Record<string, string[]> = {
  tv: ['series', 'season', 'disc_number', 'episode_range'], movie: ['title', 'release_year', 'disc_number'],
  music: ['artist', 'album', 'disc_number', 'track_count'], audiobook: ['book_title', 'author', 'disc_number', 'track_count'],
}
export const NUMERIC = ['season', 'disc_number', 'track_count', 'release_year']
export const LABEL: Record<string, string> = {
  series: 'Full series name', title: 'Movie title', season: 'Season', disc_number: 'Disc number', episode_range: 'First and last episode',
  release_year: 'Release year', artist: 'Artist', album: 'Album title', track_count: 'Track count', book_title: 'Book or audio-drama title',
  author: 'Author', edition: 'Edition', printed_identifier: 'Printed identifier', disc_format: 'Disc format',
}
export const isShown = (name: string, category: string) => name === 'edition' || (VISIBLE[category] ?? []).includes(name)

const hasInput = (name: string, f: FieldState) => (name === 'episode_range' ? Boolean(f.start || f.end) : f.value.trim() !== '')

export function entry(name: string, f: FieldState, firstImage: string | undefined): Entry {
  if (f.evidence === 'unknown' || !hasInput(name, f)) return { status: 'unknown', value: null, source: null }
  const value = name === 'episode_range' ? { start: f.start ? Number(f.start) : null, end: f.end ? Number(f.end) : null }
    : NUMERIC.includes(name) ? Number(f.value) : f.value.trim()
  const source = f.evidence === 'visible' ? { kind: 'visible' as const, image_id: f.snapshot || firstImage }
    : { kind: 'independent' as const, reference: f.reference.trim() }
  return { status: 'validated', value, source }
}

/** Per-field error, or '' when valid. */
export function fieldError(name: string, f: FieldState, shown: boolean): string {
  if (!shown) return ''
  if (f.evidence === 'unknown' && hasInput(name, f)) return 'Choose visible or independently confirmed, or clear this value.'
  const e = entry(name, f, undefined)
  if (f.evidence === 'independent' && e.status === 'validated' && !f.reference.trim()) return 'Enter an independent source/reference for this field, or choose Unknown.'
  if (e.status === 'validated' && name === 'episode_range' && f.start && f.end && Number(f.start) > Number(f.end)) return 'First episode must not exceed last episode.'
  if (e.status === 'validated' && NUMERIC.includes(name)) {
    const v = e.value as number
    if (!Number.isInteger(v) || v < 1 || v > (name === 'release_year' ? 9999 : 999)) return 'Enter a positive number in the allowed range.'
  }
  return ''
}

export function buildSave(category: string, fields: Record<string, FieldState>, firstImage: string | undefined) {
  const get = (n: string) => entry(n, fields[n] ?? emptyField(), firstImage)
  const unknown: Entry = { status: 'unknown', value: null, source: null }
  const shown = (n: string) => isShown(n, category)
  const truth = Object.fromEntries(TRUTH.map(n => [n, ['media_type', 'franchise'].includes(n) || !shown(n) ? unknown : get(n)]))
  const additional = Object.fromEntries(EXTRA.filter(n => (VISIBLE[category] ?? []).includes(n)).map(n => [n, get(n)]))
  const id = get('printed_identifier')
  return { fields: truth, additional_fields: additional, disc_format: get('disc_format'),
    printed_identifier: id.status === 'unknown' ? null : { value: id.value, source: id.source } }
}
