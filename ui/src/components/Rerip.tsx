import { useState } from 'react'
import { RotateCcw } from 'lucide-react'
import { api } from '../lib/api'
import type { Job, ReripArmed } from '../lib/types'
import { Button, cx } from './ui'

/** A finished, physical job with failed titles can be continued by re-inserting its disc. */
export function canRerip(job: Job) {
  return !job.active && !job.simulated && ['review', 'interrupted'].includes(job.state) &&
    job.sources.some(s => s.state === 'failed' || s.state === 'interrupted')
}

/** Pre-selects this job for the next inserted disc (one-shot, 60 minutes). */
export function ReripButton({ job, armed, onChanged, className }: { job: Job; armed?: ReripArmed | null; onChanged: () => void; className?: string }) {
  const [state, setState] = useState<{ busy: boolean; error?: string }>({ busy: false })
  if (!canRerip(job)) return null
  const active = armed?.cycle === job.id
  const arm = async () => {
    setState({ busy: true })
    try { await api('/api/rerip/arm', { json: { cycle: job.id } }); setState({ busy: false }); onChanged() }
    catch (e) { setState({ busy: false, error: e instanceof Error ? e.message : String(e) }) }
  }
  return (
    <div className={cx('grid gap-1', className)}>
      <Button type="button" onClick={() => void arm()} disabled={state.busy || active}
        title="Insert this disc next: only its failed titles are read if the scan matches exactly">
        <RotateCcw size={16} />{active ? 'Armed for next disc' : 'Next disc: re-rip'}</Button>
      {state.error && <span role="alert" className="text-[13px] text-err">{state.error}</span>}
    </div>
  )
}

/** Always visible while a re-rip is armed, so the operator knows what UARM expects next. */
export function ReripBanner({ armed, onChanged }: { armed: ReripArmed; onChanged: () => void }) {
  const [error, setError] = useState('')
  const until = new Date(armed.expires_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  const titles = armed.titles.length ? ` (titles ${armed.titles.join(', ')})` : ''
  const cancel = async () => {
    try { await api('/api/rerip/disarm', { json: {} }); onChanged() }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  return (
    <div role="status" className="flex flex-wrap items-center gap-3 rounded-card border border-progress bg-surface px-4 py-3 text-[14px]">
      <RotateCcw size={18} className="text-progress" />
      <span className="flex-1">Next disc: re-rip of <b>{armed.label ?? `job ${armed.cycle.slice(0, 8)}`}</b>{titles}, valid until {until}. Other titles are reused if the scan matches exactly; otherwise the whole disc is read.</span>
      <Button type="button" onClick={() => void cancel()}>Cancel</Button>
      {error && <span role="alert" className="w-full text-[13px] text-err">{error}</span>}
    </div>
  )
}
