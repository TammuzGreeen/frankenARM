import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import type { Status } from '../lib/types'
import { DatasetView } from './DatasetView'
import { HistoryView } from './HistoryView'
import { ToolsView } from './ToolsView'
import { Button, Card, cx, Pre, TechnicalDetails } from './ui'

interface Focus {
  config: { mode: 'auto' | 'manual'; manual_position: number }
  position?: number | null; sharpness?: number | null; autofocus_status?: string | null
  manual?: { min: number; max: number; step: number } | null
  previous_available?: boolean
  [key: string]: unknown
}
interface Reference { id?: string; trusted?: boolean; file?: string; aliases?: unknown; provenance?: unknown; facts?: Record<string, unknown>; expected_count?: number; [key: string]: unknown }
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
  const [selected, setSelected] = useState('all')
  const [discdbMsg, setDiscdbMsg] = useState<{ text: string; url?: string } | null>(null)
  const [format, setFormat] = useState('json')
  const [text, setText] = useState('')
  const [importMsg, setImportMsg] = useState<{ text: string; bad?: boolean } | null>(null)
  const discdb = async () => {
    try {
      const r = await api<{ compatible: number; records: number; errors: unknown; url: string }>('/api/masterlists/discdb-export', { json: { id: selected } })
      setDiscdbMsg({ text: `${r.compatible}/${r.records} compatible; ${JSON.stringify(r.errors)} · local handoff only, never submitted.`, url: r.url })
    } catch (e) { setDiscdbMsg({ text: e instanceof Error ? e.message : String(e) }) }
  }
  const doImport = async () => {
    try {
      const r = await api<{ file: string; publication_status: string }>('/api/masterlists/import', { json: { text, format } })
      setImportMsg({ text: `Imported ${r.file}: ${r.publication_status}` }); setText(''); void load()
    } catch (e) { setImportMsg({ text: e instanceof Error ? e.message : String(e), bad: true }) }
  }
  const load = () => api<{ items: Reference[] }>('/api/masterlists').then(d => { setItems(d.items); setError(null) }).catch(e => setError(e.message))
  const shown = (items ?? []).filter(r => JSON.stringify(r.facts ?? {}).toLowerCase().includes(query.toLowerCase())).slice(0, 50)
  return (
    <Card className="p-4">
      <h3 className="text-[15px] font-semibold">Masterlists</h3>
      <p className="mt-1 text-[13px] text-fg-muted">Pinned references are trusted descriptive data. Web uploads remain unverified; neither legacy approval nor franchise similarity establishes a source mapping.</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button onClick={() => void load()}>View masterlists</Button>
        <a className="inline-flex min-h-11 items-center rounded-btn border border-border-strong bg-interactive px-4 text-[15px] font-medium" href="/api/masterlists/export" download="uarm-masterlists.zip">Export all (ZIP)</a>
        <Button onClick={() => void discdb()}>TheDiscDB handoff</Button>
      </div>
      {discdbMsg && <p role="status" className="mt-2 text-[13px] text-fg-2">{discdbMsg.text}{discdbMsg.url && <> <a className="text-progress underline" href={discdbMsg.url} download="uarm-discdb-handoff.json">Download handoff/report</a></>}</p>}
      {error && <p role="status" className="mt-2 text-[13px] text-err">{error}</p>}
      {items && (
        <div className="mt-3 grid gap-2">
          <input className={input} placeholder="Search identity, season or disc" value={query} onChange={e => setQuery(e.target.value)} aria-label="Search masterlists" />
          <ul className="grid gap-1 text-[13px]">{shown.map((r, i) => (
            <li key={r.id ?? i} className="flex justify-between gap-3 border-b border-border py-1.5">
              <span>{r.trusted ? '' : '(unverified) '}{String(r.facts?.series ?? r.facts?.title ?? 'unresolved')} · S{String(r.facts?.season ?? '—')} D{String(r.facts?.disc ?? '—')}</span>
              {r.id && <span className="flex gap-2"><a className="text-progress underline" href={`/api/masterlists/export?id=${encodeURIComponent(r.id)}&format=json`}>JSON</a>
                <a className="text-progress underline" href={`/api/masterlists/export?id=${encodeURIComponent(r.id)}&format=yaml`}>YAML</a></span>}
            </li>))}</ul>
          <p className="text-[12px] text-fg-muted">{items.length} references</p>
        </div>
      )}
      <div className="mt-4 grid gap-2 border-t border-border pt-4">
        <label className="grid gap-1 text-[13px] text-fg-2">Handoff / export scope
          <select className={input} value={selected} onChange={e => setSelected(e.target.value)}>
            <option value="all">All references</option>{(items ?? []).map(r => r.id && <option key={r.id} value={r.id}>{r.id} · {r.trusted ? 'trusted' : 'unverified'}</option>)}</select></label>
        <h4 className="mt-2 text-[14px] font-medium">Import Recognition Helper reference</h4>
        <select className={input} aria-label="Import format" value={format} onChange={e => setFormat(e.target.value)}><option value="json">JSON</option><option value="yaml">YAML</option></select>
        <textarea className={cx(input, 'min-h-32 py-2 font-mono text-[13px]')} value={text} onChange={e => setText(e.target.value)} aria-label="Reference document" placeholder="Paste a reference or historical discs document" />
        <div><Button disabled={!text.trim()} onClick={() => void doImport()}>Import unverified reference</Button></div>
        {importMsg && <p role="status" className={cx('text-[13px]', importMsg.bad ? 'text-err' : 'text-ok')}>{importMsg.text}</p>}
      </div>
    </Card>
  )
}

type Tab = 'general' | 'history' | 'dataset' | 'tools'
const TABS: [Tab, string][] = [['general', 'Settings'], ['history', 'History'], ['dataset', 'Dataset'], ['tools', 'Tools']]

export function SettingsView({ status, onChanged }: { status: Status | null; onChanged: () => void }) {
  const [tab, setTab] = useState<Tab>('general')
  return (
    <div className="grid gap-4">
      <div role="tablist" aria-label="Sections" className="flex gap-1 overflow-x-auto rounded-btn border border-border p-1">
        {TABS.map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}
            className={cx('min-h-11 flex-1 whitespace-nowrap rounded-btn px-3 text-[14px] font-medium', tab === id ? 'bg-interactive text-fg' : 'text-fg-muted hover:text-fg')}>{label}</button>
        ))}
      </div>
      {tab === 'general' && (
        <>
          <CameraFocus />
          <Masterlists />
          <Card><TechnicalDetails title="Status and safety"><Pre value={status} /></TechnicalDetails></Card>
        </>
      )}
      {tab === 'history' && <HistoryView />}
      {tab === 'dataset' && <DatasetView status={status} />}
      {tab === 'tools' && <ToolsView status={status} onChanged={onChanged} />}
    </div>
  )
}
