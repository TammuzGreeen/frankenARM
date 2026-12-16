import { useCallback, useEffect, useState } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { api } from '../lib/api'
import type { Overview } from '../lib/types'
import { JobDetails } from './JobDetails'
import { PublishControl } from './PublishControl'
import { ReripButton } from './Rerip'
import { SourceReview, type CycleRecord } from './SourceReview'
import { Badge, Button, Card, cx, Pre } from './ui'

interface Row {
  id: string; category: string; state: string; category_pending: boolean; created_at: string; photo: string | null
  simulated: boolean; recognition_error: string; problem: string; sources: Record<string, number>
  corrected: { category: string; facts: Record<string, unknown> } | null
  catalogue: Record<string, unknown> | null
}
const PAGE = 20

function Entry({ row }: { row: Row }) {
  const [open, setOpen] = useState(false)
  const [overview, setOverview] = useState<Overview | null>(null)
  const [record, setRecord] = useState<CycleRecord | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(async () => {
    try {
      const [o, r] = await Promise.all([api<Overview>(`/api/ui/overview?cycle=${row.id}`), api<CycleRecord>(`/api/cycles/${row.id}`)])
      setOverview(o); setRecord(r); setError(null)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }, [row.id])
  useEffect(() => { if (open) void load() }, [open, load])

  const counts = Object.entries(row.sources).map(([s, n]) => `${n} ${s}`).join(', ') || 'no files'
  const who = row.corrected ? Object.values(row.corrected.facts).join(' · ') : row.catalogue ? Object.values(row.catalogue).join(' · ') : ''
  return (
    <Card>
      <button type="button" aria-expanded={open} onClick={() => setOpen(o => !o)} className="flex w-full items-start gap-3 p-3 text-left">
        {row.photo ? <img src={`/api/snapshots/${encodeURIComponent(row.photo)}`} alt="" loading="lazy" className="size-14 shrink-0 rounded-btn object-cover" />
          : <div className="grid size-14 shrink-0 place-items-center rounded-btn bg-surface text-[10px] text-fg-muted">no photo</div>}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2"><Badge>{row.category_pending ? 'pending' : row.category}</Badge>
            <span className="text-[13px] text-fg-muted">{row.created_at.slice(0, 16)}{row.simulated ? ' · synthetic' : ''}</span></div>
          <p className="mt-1 truncate text-[15px] font-medium">{who || 'Unidentified disc'}</p>
          <p className={cx('text-[13px]', row.problem ? 'text-err' : 'text-fg-2')}>{row.state} · {counts}</p>
        </div>
        {open ? <ChevronUp size={18} className="mt-1 text-fg-muted" /> : <ChevronDown size={18} className="mt-1 text-fg-muted" />}
      </button>
      {open && (
        <div className="border-t border-border">
          {error && <p role="alert" className="p-4 text-[13px] text-err">{error}</p>}
          {overview?.job && record && (
            <>
              <div className="flex flex-wrap items-center gap-3 px-4 pt-3">
                {!row.simulated && <PublishControl job={overview.job} onChanged={load} />}
                <ReripButton job={overview.job} armed={overview.rerip} onChanged={load} />
              </div>
              <JobDetails job={overview.job} overview={overview} onChanged={load} />
              <div className="border-t border-border px-4 py-4">
                <h3 className="mb-3 text-[15px] font-semibold">Source files</h3>
                <div className="grid gap-3">{record.sources.map(s => <SourceReview key={s.source_id} record={record} source={s} onChanged={load} />)}</div>
                {record.evidence.no_extraction_reason && <p className="mt-3 text-[13px] text-err">{String(record.evidence.no_extraction_reason)}</p>}
              </div>
              <details className="border-t border-border px-4 py-3 text-[13px]"><summary className="min-h-8 cursor-pointer text-fg-2">Raw evidence</summary>
                <div className="mt-2"><Pre value={record.evidence} /></div></details>
            </>
          )}
        </div>
      )}
    </Card>
  )
}

export function HistoryView() {
  const [rows, setRows] = useState<Row[]>([])
  const [done, setDone] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const more = useCallback(async (offset: number) => {
    setBusy(true)
    try {
      const data = await api<{ items: Row[] }>(`/api/history?limit=${PAGE}&offset=${offset}`)
      setRows(r => (offset === 0 ? data.items : [...r, ...data.items])); setDone(data.items.length < PAGE); setError(null)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }, [])
  useEffect(() => { void more(0) }, [more])
  return (
    <div className="grid gap-3">
      {error && <p role="alert" className="text-[13px] text-err">{error}</p>}
      {rows.length === 0 && !busy && !error && <p className="text-[14px] text-fg-muted">No cycles yet.</p>}
      {rows.map(r => <Entry key={r.id} row={r} />)}
      {!done && <Button disabled={busy} onClick={() => void more(rows.length)}>{busy ? 'Loading…' : 'Load more'}</Button>}
    </div>
  )
}
