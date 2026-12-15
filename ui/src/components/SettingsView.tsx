import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { Button, Card, cx, Pre, TechnicalDetails } from './ui'

interface Focus {
  config: { mode: 'auto' | 'manual'; manual_position: number }
  position?: number | null; sharpness?: number | null; autofocus_status?: string | null
  manual?: { min: number; max: number; step: number } | null
  previous_available?: boolean
  [key: string]: unknown
}
interface Reference { id?: string; facts?: Record<string, unknown>; expected_count?: number; [key: string]: unknown }
const input = 'min-h-11 w-full rounded-btn border border-border-strong bg-interactive px-3 text-[15px]'

function CameraFocus() {
  const [focus, setFocus] = useState<Focus | null>(null)
  const [mode, setMode] = useState<'auto' | 'manual'>('auto')
  const [position, setPosition] = useState(0)
  const [message, setMessage] = useState<{ text: string; bad?: boolean } | null>(null)
  const apply = (f: Focus) => { setFocus(f); setMode(f.config.mode); setPosition(f.config.manual_position) }
  useEffect(() => { api<Focus>('/api/camera/settings').then(apply).catch(e => setMessage({ text: String(e.message ?? e), bad: true })) }, [])
  const send = async (body: unknown) => {
    try { apply(await api<Focus>('/api/camera/settings', { json: body })); setMessage({ text: 'Applied and saved. Check the live preview before capture.' }) }
    catch (e) { setMessage({ text: e instanceof Error ? e.message : String(e), bad: true }) }
  }
  const range = focus?.manual
  return (
    <Card className="p-4">
      <h3 className="text-[15px] font-semibold">Camera focus</h3>
      <p className="mt-1 text-[13px] text-fg-muted">Inspect a disc before saving: a sharp empty scene does not prove printed text is readable.</p>
      <div className="mt-3 grid gap-3">
        <label className="grid gap-1 text-[13px] text-fg-2">Mode
          <select className={input} value={mode} onChange={e => setMode(e.target.value as 'auto' | 'manual')}>
            <option value="auto">Continuous autofocus</option><option value="manual">Manual</option></select></label>
        <label className="grid gap-1 text-[13px] text-fg-2">Manual position: <span className="tnum text-fg">{position}</span>
          <input type="range" disabled={mode !== 'manual' || !range} min={range?.min ?? 0} max={range?.max ?? 1} step={range?.step ?? 1}
            value={position} onChange={e => setPosition(Number(e.target.value))} className="h-11" /></label>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" onClick={() => void send({ action: 'save', mode, manual_position: position })}>Save camera settings</Button>
          <Button disabled={!focus?.previous_available} onClick={() => void send({ action: 'restore' })}>Restore previous</Button>
          <Button onClick={() => void send({ action: 'reset' })}>Reset to autofocus</Button>
        </div>
        {message && <p role="status" className={cx('text-[13px]', message.bad ? 'text-err' : 'text-ok')}>{message.text}</p>}
      </div>
    </Card>
  )
}

function Masterlists() {
  const [items, setItems] = useState<Reference[] | null>(null)
  const [query, setQuery] = useState('')
  const [error, setError] = useState<string | null>(null)
  const load = () => api<{ items: Reference[] }>('/api/masterlists').then(d => { setItems(d.items); setError(null) }).catch(e => setError(e.message))
  const shown = (items ?? []).filter(r => JSON.stringify(r.facts ?? {}).toLowerCase().includes(query.toLowerCase())).slice(0, 50)
  return (
    <Card className="p-4">
      <h3 className="text-[15px] font-semibold">Masterlists</h3>
      <p className="mt-1 text-[13px] text-fg-muted">Pinned references are trusted descriptive data. Web imports stay unverified and are managed in the legacy console.</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button onClick={() => void load()}>View masterlists</Button>
        <a className="inline-flex min-h-11 items-center rounded-btn border border-border-strong bg-interactive px-4 text-[15px] font-medium" href="/api/masterlists/export" download="uarm-masterlists.zip">Export all (ZIP)</a>
      </div>
      {error && <p role="status" className="mt-2 text-[13px] text-err">{error}</p>}
      {items && (
        <div className="mt-3 grid gap-2">
          <input className={input} placeholder="Search identity, season or disc" value={query} onChange={e => setQuery(e.target.value)} aria-label="Search masterlists" />
          <ul className="grid gap-1 text-[13px]">{shown.map((r, i) => (
            <li key={r.id ?? i} className="flex justify-between gap-3 border-b border-border py-1.5">
              <span>{String(r.facts?.series ?? r.facts?.title ?? 'unresolved')} · S{String(r.facts?.season ?? '—')} D{String(r.facts?.disc ?? '—')}</span>
              {r.id && <span className="flex gap-2"><a className="text-progress underline" href={`/api/masterlists/export?id=${encodeURIComponent(r.id)}&format=json`}>JSON</a>
                <a className="text-progress underline" href={`/api/masterlists/export?id=${encodeURIComponent(r.id)}&format=yaml`}>YAML</a></span>}
            </li>))}</ul>
          <p className="text-[12px] text-fg-muted">{items.length} references</p>
        </div>
      )}
    </Card>
  )
}

export function SettingsView({ status }: { status: unknown }) {
  return (
    <div className="grid gap-4">
      <h2 className="text-[20px] font-semibold">Settings</h2>
      <CameraFocus />
      <Masterlists />
      <Card className="p-4">
        <h3 className="text-[15px] font-semibold">More tools</h3>
        <p className="mt-1 text-[13px] text-fg-muted">History, physical-disc dataset capture, controlled simulation and masterlist import keep working in the existing console until their placement is agreed.</p>
        <a className="mt-3 inline-flex min-h-11 items-center rounded-btn border border-border-strong bg-interactive px-4 text-[15px] font-medium" href="/">Open legacy console</a>
      </Card>
      <Card><TechnicalDetails title="Status and safety"><Pre value={status} /></TechnicalDetails></Card>
    </div>
  )
}
