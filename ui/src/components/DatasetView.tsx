import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { buildSave, emptyField, EXTRA, fieldError, isShown, LABEL, TRUTH, type Evidence, type FieldState } from '../lib/dataset'
import type { Status } from '../lib/types'
import { Button, Card, cx } from './ui'
import { WebcamCard } from './WebcamCard'

interface ImageRow {
  image_id: string; sha256: string; inspection?: { sha256: string } | null; crop?: unknown
  capture_metadata: { captured_utc?: string; qualification?: { status: string; reason: string; selected_metrics?: { sharpness: number }; peak_sharpness: number; frames_examined: number; duration_seconds: number } }
}
interface Draft { draft_id: string; images: ImageRow[] }
interface DStatus { disc_count: number; image_count: number; manifest: string; capture_available: boolean }
interface Saved { physical_disc_id: string; images: number }

const input = 'min-h-11 w-full rounded-btn border border-border-strong bg-interactive px-3 text-[15px]'
const DRAFT_KEY = 'uarm-dataset-draft'
const formKey = (id: string) => `uarm-dataset-form-${id}`
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms))
const CATEGORIES: [string, string][] = [['tv', 'TV series'], ['movie', 'Movie'], ['music', 'Music'], ['audiobook', 'Audiobook / audio drama']]
const NAMES = TRUTH.filter(n => !['media_type', 'franchise'].includes(n) && n !== 'edition')
const EXTRAS = EXTRA.filter(n => ['release_year', 'artist', 'album', 'track_count', 'book_title', 'author'].includes(n))

function Field({ name, f, images, error, onChange }: { name: string; f: FieldState; images: ImageRow[]; error: string; onChange: (f: FieldState) => void }) {
  const set = (p: Partial<FieldState>) => onChange({ ...f, ...p })
  return (
    <div className="grid gap-1.5 rounded-btn border border-border p-3" data-field={name}>
      <label className="grid gap-1 text-[13px] text-fg-2">{LABEL[name] ?? name}
        {name === 'disc_format' ? (
          <select className={input} value={f.value} onChange={e => set({ value: e.target.value })}>
            {[['', 'Unknown'], ['dvd', 'DVD'], ['blu-ray', 'Blu-ray'], ['cd', 'CD']].map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
        ) : name === 'episode_range' ? (
          <span className="grid grid-cols-2 gap-2">
            <input className={input} type="number" min={1} max={999} placeholder="First episode" aria-label="First episode" value={f.start} onChange={e => set({ start: e.target.value })} />
            <input className={input} type="number" min={1} max={999} placeholder="Last episode" aria-label="Last episode" value={f.end} onChange={e => set({ end: e.target.value })} /></span>
        ) : (
          <input className={input} autoComplete="off" value={f.value} placeholder={name === 'edition' ? 'Optional / leave unknown' : ''}
            {...(['season', 'disc_number', 'track_count', 'release_year'].includes(name) ? { type: 'number', min: 1 } : {})} onChange={e => set({ value: e.target.value })} />
        )}
      </label>
      <details className="text-[13px]" open={f.evidence !== 'visible'}>
        <summary className="min-h-8 cursor-pointer text-fg-muted">Evidence (optional)</summary>
        <div className="mt-2 grid gap-2">
          <select className={input} aria-label="Evidence" value={f.evidence} onChange={e => set({ evidence: e.target.value as Evidence })}>
            <option value="visible">Visible on retained snapshot</option><option value="independent">Independently confirmed</option><option value="unknown">Not confirmed</option></select>
          {f.evidence === 'visible' && images.length > 1 && (
            <select className={input} aria-label="Snapshot" value={f.snapshot || images[0]?.image_id} onChange={e => set({ snapshot: e.target.value })}>
              {images.map(i => <option key={i.image_id} value={i.image_id}>{i.image_id.slice(0, 12)}</option>)}</select>)}
          {f.evidence === 'independent' && <input className={input} maxLength={500} aria-label="Reference" placeholder="Required source/reference and what it confirms" value={f.reference} onChange={e => set({ reference: e.target.value })} />}
        </div>
      </details>
      {error && <p role="alert" className="text-[13px] text-err">{LABEL[name] ?? name}: {error}</p>}
    </div>
  )
}

export function DatasetView({ status }: { status: Status | null }) {
  const [info, setInfo] = useState<DStatus | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState(false)
  const [capturing, setCapturing] = useState(false)
  const [message, setMessage] = useState('')
  const [category, setCategory] = useState('')
  const [fields, setFields] = useState<Record<string, FieldState>>({})
  const [notes, setNotes] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [uncertain, setUncertain] = useState(false)
  const restored = useRef(false)
  const get = (n: string) => fields[n] ?? emptyField()

  // The photography mode is only active while this view is open.
  useEffect(() => {
    let on = true
    api('/api/diagnostic/mode', { json: { enabled: true } }).catch(e => on && setMessage(String(e.message ?? e)))
    return () => { on = false; void api('/api/diagnostic/mode', { json: { enabled: false } }).catch(() => undefined) }
  }, [])

  const refresh = useCallback(async () => {
    try { setInfo(await api<DStatus>('/api/dataset/status')) } catch (e) { setMessage(e instanceof Error ? e.message : String(e)) }
  }, [])
  const clear = (id: string) => { localStorage.removeItem(DRAFT_KEY); try { sessionStorage.removeItem(formKey(id)) } catch { /* ignore */ } }
  const reset = () => { setCategory(''); setFields({}); setNotes(''); setErrors({}) }

  // Recover an unsaved draft after reload; never create a duplicate disc.
  useEffect(() => {
    void (async () => {
      await refresh()
      const id = localStorage.getItem(DRAFT_KEY)
      if (!id) { restored.current = true; return }
      try {
        const r = await api<{ state: string; images: number }>(`/api/dataset/save-status?draft_id=${encodeURIComponent(id)}`)
        if (r.state === 'saved') { clear(id); setMessage(`Saved disc ${id} with ${r.images} snapshots (confirmed after reconnect).`) }
        else if (r.state === 'draft') {
          setDraft(await api<Draft>(`/api/dataset/draft/${encodeURIComponent(id)}`))
          try {
            const s = JSON.parse(sessionStorage.getItem(formKey(id)) ?? 'null')
            if (s) { setCategory(s.category ?? ''); setFields(s.fields ?? {}); setNotes(s.notes ?? '') }
          } catch { /* ignore */ }
        } else throw new Error('uncertain')
      } catch { setMessage('Unable to verify saved draft status. Existing draft ID and form entries are preserved; do not create a duplicate disc.') }
      restored.current = true
    })()
  }, [refresh])
  useEffect(() => {
    if (!draft || !restored.current) return
    try { sessionStorage.setItem(formKey(draft.draft_id), JSON.stringify({ category, fields, notes })) } catch { /* in-memory only */ }
  }, [draft, category, fields, notes])

  const guard = async (fn: () => Promise<void>) => {
    setBusy(true)
    try { await fn() } catch (e) { setMessage(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  const create = () => guard(async () => {
    const d = await api<Draft>('/api/dataset/new', { json: {} })
    localStorage.setItem(DRAFT_KEY, d.draft_id); setDraft(d); reset()
    setMessage('Present one physical disc; capture one or more full-frame snapshots.'); await refresh()
  })
  const capture = async () => {
    if (!draft) return
    setBusy(true); setCapturing(true)
    try {
      await sleep(1200)
      const row = await api<ImageRow>('/api/dataset/capture', { json: { draft_id: draft.draft_id } })
      setDraft(d => (d ? { ...d, images: [...d.images, row] } : d))
      setMessage('Inspect the full-frame still; delete it to retake before saving.')
    } catch (e) { setMessage(e instanceof Error ? e.message : String(e)) } finally { setBusy(false); setCapturing(false); void refresh() }
  }
  const remove = (image: string) => draft && guard(async () => { setDraft(await api<Draft>('/api/dataset/delete', { json: { draft_id: draft.draft_id, image_id: image } })); await refresh() })

  const save = async () => {
    if (!draft || busy) return
    const errs: Record<string, string> = {}
    if (!category) { setMessage('Select a media category.'); return }
    for (const n of [...NAMES, 'edition', ...EXTRAS, 'printed_identifier', 'disc_format']) {
      const shown = n === 'printed_identifier' || n === 'disc_format' || isShown(n, category)
      const err = fieldError(n, get(n), shown); if (err) errs[n] = err
    }
    setErrors(errs)
    if (Object.keys(errs).length) { setMessage('Save blocked: correct the highlighted fields. Your entries are preserved.'); return }
    const legacy = draft.images.filter(r => r.capture_metadata?.qualification?.status !== 'qualified' || !r.inspection)
    if (legacy.length) { setMessage(`Save blocked: ${legacy.length} legacy or unqualified snapshot(s) in this draft. Delete / retake those snapshots; the other images and form entries remain intact.`); return }
    setBusy(true); setMessage('Saving disc and ground truth…')
    const id = draft.draft_id, ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 15000)
    const built = buildSave(category, fields, draft.images[0]?.image_id)
    try {
      const saved = await api<Saved>('/api/dataset/save', { signal: ctl.signal, json: { draft_id: id, media_category: category, media_category_source: null, ...built, notes } })
      clear(id); setDraft(null); reset(); setMessage(`Saved disc ${saved.physical_disc_id} with ${saved.images} original snapshots. Select New / next disc.`); await refresh()
    } catch (e) {
      if ((e as Error).name === 'AbortError' || e instanceof TypeError) {
        try {
          const r = await api<{ state: string; images: number }>(`/api/dataset/save-status?draft_id=${encodeURIComponent(id)}`)
          if (r.state === 'saved') { clear(id); setDraft(null); reset(); setMessage(`Saved disc ${id} with ${r.images} snapshots (confirmed after response timeout).`); await refresh() }
          else setMessage('Save timed out; draft and entries preserved. Check save status before retrying.')
        } catch { setUncertain(true); setMessage('Save status uncertain. Draft and entries preserved; do not submit again until status can be checked.') }
      } else setMessage(`Save failed: ${e instanceof Error ? e.message : String(e)}. Entries preserved.`)
    } finally { clearTimeout(timer); setBusy(false) }
  }

  const setField = (n: string) => (f: FieldState) => setFields(s => ({ ...s, [n]: f }))
  const available = info?.capture_available === true
  const images = draft?.images ?? []
  const render = (n: string) => <Field key={n} name={n} f={get(n)} images={images} error={errors[n] ?? ''} onChange={setField(n)} />

  return (
    <div className="grid gap-4">
      <WebcamCard streamAvailable={status?.camera_stream_available ?? false} captureActive={capturing || status?.physical_active === true} />
      <Card className="p-4">
        <h3 className="text-[15px] font-semibold">Physical-disc webcam dataset</h3>
        <p className="mt-1 text-[13px] text-fg-muted">Photo only: no optical scan, rip, model, Engram or publication. Place one disc in view and inspect each retained photo.</p>
        <p className="mt-2 text-[13px] text-fg-2">{info ? `${info.disc_count} discs · ${info.image_count} snapshots saved · ${info.manifest}${available ? '' : ' · Host camera capture unavailable'}` : 'Loading…'}</p>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button disabled={!!draft || busy} onClick={() => void create()}>New / next disc</Button>
          <Button disabled={!available || !draft || busy || images.length >= 8} onClick={() => void capture()}>Capture full-frame snapshot</Button>
        </div>
        {message && <p role="status" aria-live="polite" className={cx('mt-2 text-[13px]', /fail|block|unable|uncertain/i.test(message) ? 'text-err' : 'text-fg-2')}>{message}</p>}
      </Card>
      {images.map(row => {
        const q = row.capture_metadata.qualification
        const base = `/api/dataset/draft/${draft?.draft_id}/${row.image_id}`
        const url = row.inspection ? `${base}-inspection.jpg?v=${encodeURIComponent(row.inspection.sha256)}` : ''
        return (
          <Card key={row.image_id} className="p-3">
            {url && <img src={url} alt={`Upright inspection of capture ${row.image_id}`} className="w-full rounded-btn" />}
            <div className="mt-2 flex flex-wrap gap-x-3 text-[13px]">
              {url ? <a className="text-progress underline" href={url} target="_blank" rel="noopener">Open full resolution</a> : <span className="text-err">Inspection unavailable; retake this legacy snapshot</span>}
              <a className="text-progress underline" href={base + '.jpg'} download={`${row.image_id}-original.jpg`}>Download original</a>
              {row.crop ? <a className="text-progress underline" href={base + '-crop.jpg'} target="_blank" rel="noopener">Disc-region crop</a> : null}
            </div>
            <p className="mt-1 break-all text-[12px] text-fg-muted">{row.capture_metadata.captured_utc ?? 'Capture time unavailable'} · SHA-256 {row.sha256}</p>
            <p className={cx('text-[13px]', q ? 'text-fg-2' : 'text-err')}>{q ? `${q.status}: ${q.reason}; sharpness ${q.selected_metrics?.sharpness}, peak ${q.peak_sharpness}, frames ${q.frames_examined}, ${q.duration_seconds}s` : 'Legacy snapshot: no quality qualification. Delete / retake before saving.'}</p>
            <div className="mt-2"><Button disabled={busy} onClick={() => void remove(row.image_id)}>Delete / retake this snapshot</Button></div>
          </Card>
        )
      })}
      {draft && images.length > 0 && (
        <Card className="p-4">
          <form className="grid gap-3" aria-busy={busy} onSubmit={e => { e.preventDefault(); void save() }}>
            <h3 className="text-[15px] font-semibold">Identify this disc</h3>
            <p className="text-[13px] text-fg-muted">Enter only what you know. Populated fields default to “visible on snapshot” <strong>only if that information really appears in the photograph</strong>. For other information, open its evidence control and choose independently confirmed with a reference. Leave unknown information empty.</p>
            <label className="grid gap-1 text-[13px] text-fg-2">Media category
              <select className={input} value={category} onChange={e => setCategory(e.target.value)}>
                <option value="">Select…</option>{CATEGORIES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></label>
            {category && NAMES.filter(n => isShown(n, category)).map(render)}
            {category && EXTRAS.filter(n => isShown(n, category)).map(render)}
            {render('disc_format')}
            <details className="rounded-btn border border-border p-3"><summary className="min-h-8 cursor-pointer text-[14px]">Optional advanced metadata</summary>
              <div className="mt-2 grid gap-3">{render('edition')}{render('printed_identifier')}</div></details>
            <label className="grid gap-1 text-[13px] text-fg-2">Optional notes
              <textarea className={cx(input, 'py-2')} rows={3} maxLength={1000} value={notes} onChange={e => setNotes(e.target.value)} /></label>
            <div><Button type="submit" variant="primary" disabled={busy || uncertain}>Save disc and ground truth</Button></div>
          </form>
        </Card>
      )}
    </div>
  )
}
