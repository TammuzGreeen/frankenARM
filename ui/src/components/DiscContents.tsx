import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { initialAssignments, verdictText, type Assignment, type DiscMapping } from '../lib/discMapping'
import type { Job } from '../lib/types'
import { Button, cx } from './ui'
import type { CycleRecord } from './SourceReview'

const input = 'min-h-11 min-w-0 w-full rounded-btn border border-border-strong bg-interactive px-3 text-[15px]'
interface PreviewItem { source_id: number; eligible: boolean; filename?: string; reason?: string; state: string; id?: string }
interface Preview { preview_token: string; items: PreviewItem[] }
interface Suggestion { provider: string; value: string }

function SourceLabel({ selected, suggestions, onSelect }: {
  selected: string; suggestions: Suggestion[]; onSelect: (s: Suggestion) => void
}) {
  return <details className="relative text-[12px]">
    <summary className={cx('cursor-pointer list-none text-right', selected === 'Engram' ? 'text-ok'
      : selected === 'Masterlist' ? 'text-wait' : 'text-fg-muted')}>{selected}</summary>
    <div className="absolute right-0 z-10 mt-1 grid w-56 gap-1 rounded-btn border border-border-strong bg-app p-2 shadow-sm">
      {suggestions.length ? suggestions.map((s, i) => <button type="button" className="min-h-11 break-words p-2 text-left hover:bg-interactive"
        key={i} onClick={e => { onSelect(s); e.currentTarget.closest('details')?.removeAttribute('open') }}>
        {s.provider}: {s.value || 'No result'}
      </button>) : <span className="p-2">No provider alternatives recorded.</span>}
    </div>
  </details>
}

/** Cycle-keyed workspace, shared by current-job and History details. */
export function DiscContents({ job, record, onChanged }: { job: Job; record: CycleRecord | null; onChanged: () => void }) {
  const [mapping, setMapping] = useState<DiscMapping | null>(null)
  const [disc, setDisc] = useState({ series: '', season: '', disc: '' })
  const [rows, setRows] = useState<Assignment[]>([])
  const [origins, setOrigins] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [results, setResults] = useState<PreviewItem[]>([])
  const dirty = useRef(false)
  const revision = useRef(0)
  const alive = useRef(true)
  const loading = useRef(0)
  const pending = useRef(false)
  useEffect(() => {
    if (record?.id !== job.id) return
    const latest = new Map<number, { source_id: number; intent: string; facts: { request_id?: string } }>()
    for (const entry of record.evidence.manual_history ?? []) latest.set(entry.source_id, entry)
    const previous = [...latest.values()].filter(h => ['release_corrected', 'correct', 'publish'].includes(h.intent) && h.facts.request_id)
      .map(h => ({ source_id: h.source_id, eligible: false, state: 'requested', id: h.facts.request_id }))
    setResults(current => current.length ? current : previous)
  }, [record, job.id])

  const load = useCallback(async () => {
    const sequence = ++loading.current
    const generation = revision.current
    try {
      const m = await api<DiscMapping>(`/api/disc-mapping?cycle=${encodeURIComponent(job.id)}`)
      if (!alive.current || sequence !== loading.current || generation !== revision.current) return
      setMapping(m)
      if (!dirty.current && !pending.current) {
        const d = m.confirmed?.disc ?? m.disc
        setDisc({ series: d.series ?? '', season: String(d.season ?? ''), disc: String(d.disc ?? '') })
        setRows(initialAssignments(m))
      }
    } catch (e) { if (alive.current) setMessage(e instanceof Error ? e.message : String(e)) }
  }, [job.id])
  useEffect(() => {
    alive.current = true
    void load()
    const timer = window.setInterval(() => { void load() }, 3000)
    return () => { alive.current = false; window.clearInterval(timer) }
  }, [load])

  const edit = () => { dirty.current = true; revision.current++; loading.current++; setPreview(null); setMessage('Unsaved changes') }
  const changeRow = (index: number, patch: Partial<Assignment>, field: string, origin = 'Manual') => {
    edit(); setRows(current => current.map((r, i) => i === index ? { ...r, ...patch } : r))
    setOrigins(o => ({ ...o, [`${index}.${field}`]: origin }))
  }
  const run = async (action: () => Promise<void>) => {
    if (pending.current) return
    pending.current = true; setBusy(true); setMessage('')
    try { await action() }
    catch (e) { if (alive.current) setMessage(e instanceof Error ? e.message : String(e)) }
    finally { pending.current = false; if (alive.current) setBusy(false) }
  }
  const save = () => run(async () => {
    loading.current++
    const version = revision.current
    const assignments = rows.filter(r => r.sources.some(s => job.sources.some(source => source.id === s && source.state === 'complete')))
      .map(r => ({ sources: r.sources, number: r.number, title: r.title, versions: r.versions }))
    const body = { cycle: job.id, series: disc.series, season: Number(disc.season), disc: Number(disc.disc), assignments }
    let confirmation: { identities: { skipped: { source_id: number; reason: string }[] } }
    try {
      confirmation = await api('/api/disc-mapping/confirm', { json: body })
    } catch (e) {
      // The backend checks the edited assignments, not just the original proposal.
      if (!(e instanceof Error) || !e.message.includes('Engram disagrees')) throw e
      if (!window.confirm(`${e.message}\n\nExplicitly override Engram and save these assignments? This does not publish.`)) return
      confirmation = await api('/api/disc-mapping/confirm', { json: { ...body, override_engram: true } })
    }
    loading.current++
    if (confirmation.identities.skipped.length) {
      throw new Error('Corrections saved, but these files are not publication candidates: ' +
        confirmation.identities.skipped.map(i => `Source ${i.source_id}: ${i.reason}`).join('; '))
    }
    const p = await api<Preview>('/api/manual/preview-corrected', { json: { cycle: job.id } })
    if (!alive.current || version !== revision.current) return
    loading.current++
    // Keep this reviewed draft pinned for the lifetime of the workspace.
    // Polls still refresh provider status, never the operator's saved selection.
    dirty.current = true; setPreview(p); setMessage('Corrections saved. Host technical verification is still required.')
    onChanged()
  })
  const publish = () => run(async () => {
    if (!preview) return
    // Retire this token before the request. Lost network responses cannot lead
    // to a second click replaying publication; inspect host results instead.
    const token = preview.preview_token
    setPreview(null)
    const r = await api<{ items: PreviewItem[] }>('/api/manual/publish-preview', { json: { cycle: job.id, preview_token: token } })
    if (!alive.current) return
    setResults(r.items); setMessage('Publication requested. Requested is not published; check each file.'); onChanged()
  })
  const checkResults = () => run(async () => {
    const refreshed = await Promise.all(results.map(async item => {
      if (!item.id) return item
      const r = await api<{ state: string; reason?: string; path?: string }>(`/api/manual/requests/${item.id}`)
      return { ...item, state: r.state, reason: r.reason, filename: r.path ?? item.filename }
    }))
    if (alive.current) { setResults(refreshed); onChanged() }
  })
  const verify = () => run(async () => {
    await api('/api/engram/verify', { json: { cycle: job.id } })
    if (alive.current) { setMessage('Engram verification queued. Nothing has been published.'); await load() }
  })
  if (!mapping) return <div className="border-t border-border p-4 text-[14px]" role="status">{message || 'Loading disc contents…'}</div>
  const engState = mapping.engram?.state
  const engBusy = engState === 'queued' || engState === 'running'
  const candidates = preview?.items.filter(i => i.eligible).length ?? 0
  const visible = rows.map((row, index) => ({ row, index })).filter(({ row }) =>
    row.sources.some(s => job.sources.some(source => source.id === s && ['complete', 'released'].includes(source.state))))
  const failed = job.sources.filter(s => ['failed', 'interrupted'].includes(s.state))
  return <section className="border-t border-border p-4">
    <h3 className="mb-3 text-[17px] font-semibold">Run details</h3>
    <fieldset disabled={busy || job.active} className="grid min-w-0 gap-3">
      <div className="grid grid-cols-2 gap-3">
        {(['series', 'season', 'disc'] as const).map(key => <label key={key} className={cx('grid min-w-0 gap-1 text-[13px] text-fg-2', key === 'series' && 'col-span-2')}>
          <span className="flex items-center justify-between gap-2"><span>{key === 'series' ? 'Series' : key === 'season' ? 'Season' : 'Disc'}</span>
            <SourceLabel selected={origins[key] ?? (mapping.confirmed ? 'Manual' : 'Source not recorded')}
              suggestions={mapping.disc[key] == null ? [] : [{ provider: 'Disc proposal (origin not recorded)', value: String(mapping.disc[key]) }]}
              onSelect={s => { edit(); setDisc(d => ({ ...d, [key]: s.value })); setOrigins(o => ({ ...o, [key]: s.provider })) }} /></span>
          <input aria-label={key === 'series' ? 'Series' : key === 'season' ? 'Season' : 'Disc'} className={input} value={disc[key]}
            inputMode={key === 'series' ? 'text' : 'numeric'}
            onChange={e => { edit(); setDisc({ ...disc, [key]: e.target.value }); setOrigins(o => ({ ...o, [key]: 'Manual' })) }} />
        </label>)}
      </div>
    </fieldset>
    <div className="my-4 flex flex-wrap items-center justify-between gap-2 border-y border-border py-3 text-[13px]">
      <span className={engState === 'completed' ? 'text-ok' : 'text-fg-2'} role="status">
        {engState === 'completed' ? 'Engram verification finished — review individual matches'
          : engState ? `Engram: ${engState}` : mapping.engram_verify_available ? 'Engram not used' : 'Engram unavailable'}
        {mapping.engram?.error && ` — ${mapping.engram.error}`}
      </span>
      <Button disabled={busy || job.active || engBusy || !mapping.engram_verify_available} onClick={() => void verify()}>
        {engBusy ? 'Verification in progress…' : 'Verify with Engram'}
      </Button>
    </div>
    <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="text-[17px] font-semibold">{preview ? 'Filename preview' : 'Disc contents'}</h3>
      <span className="text-[12px] text-fg-muted">{visible.length} playlists · {visible.reduce((n, { row }) => n + row.sources.filter(s => job.sources.some(source => source.id === s && ['complete', 'released'].includes(source.state))).length, 0)} files</span>
    </div>
    {preview ? <div className="grid gap-3">
      {preview.items.map(item => <div key={item.source_id} className="min-w-0 border-b border-border py-2 text-[13px]">
        <p className="text-fg-muted">Source {item.source_id}</p>
        <p className="break-words [overflow-wrap:anywhere]">{item.eligible ? item.filename : item.reason}</p>
      </div>)}
      <Button variant="primary" disabled={busy || !candidates || job.active} onClick={() => void publish()}>Publish {candidates} files</Button>
      <Button disabled={busy} onClick={() => { setPreview(null); setMessage('') }}>Edit corrections</Button>
    </div> : <fieldset disabled={busy || job.active} className="grid min-w-0">
      {mapping.note && <p className="mb-2 text-[12px] text-fg-muted">{mapping.note}</p>}
      {visible.map(({ row, index }) => {
        const saved = mapping.confirmed?.assignments.find(a => a.playlist === row.playlist)
        const suggested = mapping.rows.find(a => a.playlist === row.playlist)
        const alternatives = (key: 'number' | 'title') => [
          ...(saved?.[key] != null ? [{ provider: 'Manual', value: String(saved[key]) }] : []),
          ...(suggested?.[key] != null && suggested[key] !== '' ? [{ provider: suggested.field_sources?.[key] ?? 'Source not recorded', value: String(suggested[key]) }] : []),
        ]
        return <div key={row.playlist} className="min-w-0 border-b border-border py-3">
          <div className="flex flex-wrap justify-between gap-1 text-[12px] text-fg-muted">
            <span>{row.playlist}{row.duration_seconds ? ` · ${Math.round(row.duration_seconds / 60)} min` : ''}</span>
            <span className={row.engram?.verdict === 'disagree' ? 'text-wait' : 'text-fg-2'}>Recorded: {verdictText(row.engram)}</span>
          </div>
          <div className="mt-2 grid grid-cols-[76px_minmax(0,1fr)] gap-2">
            {(['number', 'title'] as const).map(key => <label key={key} className="grid min-w-0 gap-1 text-[12px] text-fg-2">
              <span>{key === 'number' ? 'Episode' : 'Episode title'}</span>
              <SourceLabel selected={origins[`${index}.${key}`] ?? (saved ? 'Manual' : alternatives(key)[0]?.provider ?? 'No suggestion')}
                suggestions={alternatives(key)} onSelect={s => changeRow(index, { [key]: key === 'number' ? Number(s.value) : s.value }, key, s.provider)} />
              <input aria-label={`${row.playlist} ${key === 'number' ? 'episode' : 'episode title'}`} className={input}
                value={row[key] ?? ''} inputMode={key === 'number' ? 'numeric' : 'text'}
                onChange={e => changeRow(index, { [key]: key === 'number' ? (e.target.value ? Number(e.target.value) : null) : e.target.value }, key)} />
            </label>)}
          </div>
          {row.sources.map(sid => <div key={sid} className="mt-2 grid min-w-0 grid-cols-[minmax(0,1fr)_minmax(100px,140px)] items-center gap-2">
            <span className="text-[12px] text-fg-2">Source {sid}<span className="block text-fg-muted">{job.sources.find(s => s.id === sid)?.state ?? 'No extracted file'}</span></span>
            <label className="grid gap-1 text-[12px] text-fg-muted">Version · {origins[`${index}.version.${sid}`] ?? (saved ? 'Manual' : row.field_sources?.versions ?? 'Unverified')}
              <select aria-label={`Source ${sid} version`} className={input} value={row.versions[String(sid)] ?? 'unverified'}
                onChange={e => changeRow(index, { versions: { ...row.versions, [String(sid)]: e.target.value } }, `version.${sid}`)}>
                {mapping.versions.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
            </label>
          </div>)}
        </div>
      })}
      {!!visible.length && <Button className="mt-4 w-full" disabled={busy || job.active || job.simulated} onClick={() => void save()}>Use corrections and preview filenames</Button>}
    </fieldset>}
    {!!failed.length && <details className="mt-3 text-[13px] text-err">
      <summary className="min-h-11 cursor-pointer">{failed.length} failed/interrupted sources — inspect extraction errors</summary>
      {failed.map(s => <p key={s.id}>Source {s.id}: {s.error ?? s.state}</p>)}
    </details>}
    {!!results.length && <div className="mt-4 grid gap-2 text-[13px]">
      <h3 className="font-semibold">Publication results</h3>
      {results.map(r => <p key={r.source_id} className="break-words [overflow-wrap:anywhere]">Source {r.source_id}: {r.state === 'completed' ? 'Published' : r.state}{r.reason ? ` — ${r.reason}` : ''}{r.filename ? ` · ${r.filename}` : ''}</p>)}
      <Button disabled={busy} onClick={() => void checkResults()}>Check publication results</Button>
    </div>}
    {message && <p role="status" className="mt-3 text-[13px] text-fg-2">{message}</p>}
  </section>
}
