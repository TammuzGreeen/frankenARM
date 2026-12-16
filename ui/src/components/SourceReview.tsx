import { useState } from 'react'
import { api } from '../lib/api'
import { mappingLine } from '../lib/engram'
import { Button, cx, Pre } from './ui'

export interface SourceRecord { source_id: number; path: string; state: string; released_path: string | null; evidence: Record<string, unknown> }
export interface CycleRecord {
  id: string; drive: string; category: string; state: string
  evidence: Record<string, any>  // eslint-disable-line @typescript-eslint/no-explicit-any
  sources: SourceRecord[]
}
type Category = 'movie' | 'tv' | 'music' | 'audiobook'
const NAMES: Record<Category, string[]> = {
  movie: ['title', 'version'], tv: ['series', 'season', 'episode', 'version'],
  music: ['artist', 'album', 'disc', 'track', 'track_title'],
  audiobook: ['author', 'narrator', 'performer', 'book', 'part', 'disc', 'track', 'track_title'],
}
const NUMERIC = ['season', 'episode', 'track', 'part', 'disc', 'disc_total', 'year']
const input = 'min-h-11 w-full rounded-btn border border-border-strong bg-interactive px-3 text-[15px]'

function suggestions(record: CycleRecord, source: SourceRecord): Record<string, unknown> {
  const ev = record.evidence
  const decision = ev[`policy_source_${source.source_id}`] ?? {}
  const readings = Object.assign({}, ...(ev.recognition ?? []).slice().reverse().map((o: { fields?: object }) => o.fields ?? {}))
  const suggested: Record<string, any> = { ...ev.audio_metadata?.facts, ...readings, ...(decision.fields ?? {}) }
  const corrected = ev.operator_findings
  const last = (ev.manual_history ?? []).filter((h: { source_id: number }) => h.source_id === source.source_id).at(-1)
  const newer = corrected && (!last || corrected.at > last.at)
  Object.assign(suggested, newer ? {} : corrected?.facts, last?.facts?.facts, newer ? corrected.facts : {})
  return suggested
}

export function SourceReview({ record, source, onChanged }: { record: CycleRecord; source: SourceRecord; onChanged: () => void }) {
  const ev = record.evidence
  const simulated = ev.simulated !== false
  const [open, setOpen] = useState(false)
  const [category, setCategory] = useState<Category>((ev.operator_findings?.category ?? (record.category === 'unknown' ? 'movie' : record.category)) as Category)
  const sugg = suggestions(record, source)
  const initial = (name: string) => String(name === 'track' ? source.source_id
    : name === 'track_title' ? (sugg.track_titles as Record<string, string> | undefined)?.[String(source.source_id)] ?? ''
    : name === 'episode' ? sugg.episode ?? ((sugg.episodes as unknown[] | undefined)?.length === 1 ? (sugg.episodes as unknown[])[0] : '')
    : name === 'version' ? sugg.version ?? sugg.edition ?? '' : sugg[name] ?? '')
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [token, setToken] = useState<string | null>(null)
  const [msg, setMsg] = useState<string>('')
  const [busy, setBusy] = useState(false)
  const [request, setRequest] = useState<string | null>(null)
  const value = (n: string) => draft[n] ?? initial(n)
  const decision = ev[`policy_source_${source.source_id}`]
  const progress = ev[`progress_source_${source.source_id}`]
  const payload = () => {
    const facts: Record<string, unknown> = { source_id: source.source_id }
    for (const n of NAMES[category]) { const v = value(n).trim(); if (v) facts[n] = NUMERIC.includes(n) ? Number(v) : v }
    return { cycle: record.id, source_id: source.source_id, category, facts }
  }
  const run = async (fn: () => Promise<void>) => { setBusy(true); try { await fn() } catch (e) { setMsg(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) } }
  const manual = (action: 'detain' | 'correct' | 'publish' | 'delete') => run(async () => {
    if (action === 'delete' && !window.confirm('Delete this detained file permanently? Its evidence stays recorded.')) return
    if (action === 'publish' && !window.confirm('Publish even if this rip is incomplete or technically failed? Missing episodes, versions or streams will NOT be repaired. Your explicit override is audited.')) return
    const body = action === 'detain' ? { cycle: record.id, source_id: source.source_id, action } : { ...payload(), action }
    const r = await api<{ id?: string; state?: string }>('/api/manual/action', { json: body })
    setRequest(r.id ?? null)
    setMsg(r.id ? `Host request ${r.id.slice(0, 8)} queued; check the result.` : r.state ?? 'recorded')
    onChanged()
  })
  const check = () => run(async () => {
    const r = await api<{ state: string; reason?: string; path?: string }>(`/api/manual/requests/${request}`)
    setMsg(`${r.state}: ${r.reason ?? r.path ?? ''}`)
    if (r.state === 'completed') { setRequest(null); onChanged() }
  })
  const preview = () => run(async () => {
    const r = await api<{ filename: string; preview_token: string }>('/api/preview', { json: payload() })
    setToken(r.preview_token); setMsg(r.filename)
  })
  const release = () => run(async () => {
    if (!token) throw new Error('Preview the current filename first.')
    const r = await api<{ filename: string }>('/api/release', { json: { ...payload(), preview_token: token } })
    setMsg(r.filename); onChanged()
  })
  const done = source.state === 'released' || source.state === 'deleted'
  const reviewable = ['complete', 'failed', 'interrupted'].includes(source.state)
  return (
    <div className="rounded-btn border border-border p-3 text-[14px]">
      <div className="flex justify-between gap-3"><b>Source {source.source_id}</b><span className={cx(['failed', 'interrupted'].includes(source.state) ? 'text-err' : 'text-fg-2')}>{source.state}</span></div>
      <p className="mt-1 break-all text-[12px] text-fg-muted">{source.path}</p>
      {source.released_path && <p className="break-all text-[12px] text-ok">Released: {source.released_path}</p>}
      {typeof source.evidence.error === 'string' && <p className="text-[13px] text-err">Error: {source.evidence.error}</p>}
      {progress && <p className="text-[13px] text-fg-2">Extraction {progress.percent}%</p>}
      {decision && <details className="mt-1 text-[13px]"><summary className="min-h-8 cursor-pointer text-fg-2">{decision.confidence ?? 'unknown'} · {decision.classification} · {(decision.blockers ?? []).join('; ') || 'no blockers'}</summary>
        {mappingLine(decision) && <p className="mb-1 text-fg-2" data-testid="engram-mapping">{mappingLine(decision)}</p>}
        <Pre value={decision.field_evidence} /></details>}
      {!done && (
        <div className="mt-2 flex flex-wrap gap-2">
          {!simulated && <Button disabled={busy} onClick={() => void manual('detain')}>Detain</Button>}
          {reviewable && <Button aria-expanded={open} onClick={() => setOpen(o => !o)}>{open ? 'Close review' : 'Review / assign'}</Button>}
        </div>
      )}
      {open && !done && (
        <form className="mt-3 grid gap-3" onSubmit={e => { e.preventDefault(); void release() }}>
          <p className="text-[12px] text-fg-muted">Human identification is authoritative. Update and Publish releases if technically complete; the explicit override is audited.</p>
          <label className="grid gap-1 text-[13px] text-fg-2">Category
            <select className={input} value={category} onChange={e => { setCategory(e.target.value as Category); setToken(null) }}>
              {(Object.keys(NAMES) as Category[]).map(c => <option key={c}>{c}</option>)}</select></label>
          {NAMES[category].map(n => (
            <label key={n} className="grid gap-1 text-[13px] text-fg-2">{n.replaceAll('_', ' ')}
              <input className={input} value={value(n)} inputMode={NUMERIC.includes(n) ? 'numeric' : 'text'} autoComplete="off"
                onChange={e => { setDraft({ ...draft, [n]: e.target.value }); setToken(null) }} /></label>
          ))}
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy} onClick={() => void preview()}>Preview filename</Button>
            <Button type="submit" disabled={busy || !token}>Queue verified release</Button>
            {!simulated && <Button variant="primary" disabled={busy} onClick={() => void manual('correct')}>Update and publish</Button>}
            {!simulated && <Button disabled={busy} onClick={() => void manual('publish')}>Publish despite warnings</Button>}
            {!simulated && <Button variant="danger" disabled={busy} onClick={() => void manual('delete')}>Delete file</Button>}
          </div>
        </form>
      )}
      {(msg || request) && <p role="status" className="mt-2 text-[13px] text-fg-2">{msg} {request && <button type="button" className="text-progress underline" onClick={() => void check()}>Check host result</button>}</p>}
    </div>
  )
}
