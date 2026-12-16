import { useState } from 'react'
import { ChevronDown, ChevronUp, Eject, Upload } from 'lucide-react'
import { api } from '../lib/api'
import { categoryLabel, identity } from '../lib/identity'
import { emptyMessage, progressView, type ProgressTone } from '../lib/readiness'
import type { Job, Overview, Status } from '../lib/types'
import { JobDetails } from './JobDetails'
import { ReripButton } from './Rerip'
import { Badge, Button, Card, cx, Dialog } from './ui'

const barColor: Record<ProgressTone, string> = { active: 'bg-progress', done: 'bg-ok', err: 'bg-err', idle: 'bg-fg-muted' }

function ProgressBar({ job }: { job: Job | null }) {
  const view = progressView(job)
  const indeterminate = view.tone === 'active' && view.percent === null
  const total = job?.progress.total
  return (
    <div className="grid gap-2 px-4 py-4">
      <div className="flex items-baseline justify-between text-[14px]">
        <span className="text-fg-2">{view.label}</span>
        <span className="tnum text-fg">{view.percent !== null && !indeterminate ? `${Math.round(view.percent)}%` : '—'}</span>
      </div>
      <div className="flex items-center gap-3">
        <div className="relative h-1.5 flex-1 overflow-hidden rounded-full bg-track" role="progressbar" aria-label="Extraction progress"
          aria-valuemin={0} aria-valuemax={100} {...(indeterminate || view.percent === null ? {} : { 'aria-valuenow': Math.round(view.percent) })}>
          {indeterminate
            ? <div className="absolute inset-y-0 w-1/4 animate-[indet_1.6s_linear_infinite] rounded-full bg-progress" />
            : <div className={cx('h-full rounded-full transition-[width]', barColor[view.tone])} style={{ width: `${view.percent ?? 0}%` }} />}
        </div>
        <span className="tnum min-w-9 text-right text-[13px] text-fg-2">{total ? `${job?.progress.done}/${total}` : '—'}</span>
      </div>
    </div>
  )
}

export function CurrentJobCard({ status, job, overview, onChanged }: {
  status: Status | null; job: Job | null; overview: Overview | null; onChanged: () => void
}) {
  const [open, setOpen] = useState(false)
  const [eject, setEject] = useState(false)
  const [notice, setNotice] = useState<{ text: string; bad?: boolean } | null>(null)
  const [publishing, setPublishing] = useState(false)
  const [lastJob, setLastJob] = useState<string | null>(null)
  // Compare the same sentinel we store: undefined !== null would repeatedly
  // reset state before the first poll (and whenever the drive has no job).
  const jobId = job?.id ?? null
  if (jobId !== lastJob) { setLastJob(jobId); setOpen(false); setNotice(null); setPublishing(false) }

  const who = job ? identity(job) : { title: emptyMessage(status), subtitle: '' }
  const finished = job !== null && !job.active
  const failed = job !== null && (['failed', 'interrupted'].includes(job.state) || job.sources.some(s => s.state === 'failed'))

  const confirmEject = async () => {
    setEject(false)
    // Same as a hand on the eject button: the host opens the tray at once, with no job handshake.
    try {
      const sent = await api<{ id: string }>('/api/drive/eject', { json: {} })
      setNotice({ text: 'Eject requested; waiting for the host to confirm the tray opened.' })
      for (let i = 0; i < 20; i++) {
        await new Promise(r => setTimeout(r, 1000))
        const r = await api<{ state: string; reason?: string }>(`/api/drive/eject/${sent.id}`)
        if (r.state === 'opened') { setNotice({ text: 'Tray opened.' }); break }
        if (r.state === 'failed' || r.state === 'expired') { setNotice({ text: `Tray did not open: ${r.reason ?? r.state}. Open it by hand.`, bad: true }); break }
        if (i === 19) setNotice({ text: 'No confirmation from the host yet; check the tray and the supervisor.', bad: true })
      }
      onChanged()
    } catch (e) { setNotice({ text: e instanceof Error ? e.message : String(e), bad: true }) }
  }

  const publish = async () => {
    if (!job || publishing) return
    if (job.category === 'tv') { setOpen(true); return }
    setPublishing(true)
    try {
      const result = job.publish_route === 'publish-all'
        ? await api<{ queued: unknown[]; refused: { source_id: number; reason: string }[] }>('/api/manual/publish-all',
            { json: { cycle: job.id, category: job.category, facts: job.facts } })
        : await api<{ items: { source_id: number; state: string; reason?: string }[] }>('/api/manual/release-corrected', { json: { cycle: job.id } })
      const problems = 'refused' in result ? result.refused.map(r => `Track ${r.source_id}: ${r.reason}`)
        : result.items.filter(i => i.state === 'failed' || i.state === 'refused').map(i => `Title ${i.source_id}: ${i.reason ?? i.state}`)
      setNotice({ text: `Publication requested; waiting for the host to verify.${problems.length ? ' ' + problems.join('; ') : ''}`, bad: problems.length > 0 }); onChanged()
    } catch (e) { setPublishing(false); setNotice({ text: e instanceof Error ? e.message : String(e), bad: true }) }
  }

  return (
    <Card>
      <div className="flex items-start justify-between gap-3 px-4 pt-4">
        <div className="flex items-center gap-2"><Badge>{categoryLabel(job)}</Badge><span className="text-[13px] text-fg-muted">Current job</span></div>
        <button type="button" onClick={() => setEject(true)} aria-label="Interrupt job and eject disc" title="Interrupt job and eject disc"
          className="grid size-11 place-items-center rounded-btn border border-border-strong text-fg-2 hover:bg-interactive"><Eject size={20} /></button>
      </div>
      <div className="px-4 pb-4 pt-1">
        <h2 className="text-[19px] font-semibold leading-snug">{who.title}</h2>
        {who.subtitle && <p className="mt-1 text-[14px] text-fg-2">{who.subtitle}</p>}
        {job?.identity_origin === 'recognition' && <p className="mt-1 text-[12px] text-fg-muted">Automatic recognition — not yet confirmed</p>}
      </div>
      <div className="border-t border-border"><ProgressBar job={job} /></div>
      {job && (
        <div className="grid gap-2 px-4 pb-4">
          {notice && <p role="status" className={cx('text-[13px]', notice.bad ? 'text-err' : 'text-fg-2')}>{notice.text}</p>}
          {job.published ? <p className="text-[14px] font-medium text-ok" role="status">Published</p> : null}
          <div className="flex gap-2">
            {finished && !job.published ? (
              <>
                <Button className="flex-1" onClick={() => setOpen(o => !o)} aria-expanded={open} aria-controls={`job-details-${job.id}`}>Corrections</Button>
                <Button variant="primary" className="flex-1" disabled={!job.publish_candidate || publishing} onClick={() => void publish()}
                  title={job.publish_candidate ? undefined : 'Needs a finished extraction and a saved human identity (movies and TV: assign each title under Settings › History)'}>
                  <Upload size={16} />{publishing ? 'Publishing…' : 'Publish'}</Button>
              </>
            ) : (
              <Button className="w-full" onClick={() => setOpen(o => !o)} aria-expanded={open} aria-controls={`job-details-${job.id}`}>
                {open ? 'Hide details' : 'View details'}{open ? <ChevronUp size={16} /> : <ChevronDown size={16} />}</Button>
            )}
          </div>
          {failed && <p className="text-[13px] text-err">{job.problem || 'This job did not complete.'}</p>}
          <ReripButton job={job} armed={overview?.rerip} onChanged={onChanged} />
        </div>
      )}
      {job && open && overview && <JobDetails job={job} overview={overview} onChanged={onChanged} />}
      <Dialog open={eject} onClose={() => setEject(false)}
        title={job?.active ? 'Interrupt and eject?' : 'Eject disc?'}
        description={job?.active ? 'This will interrupt the current job and prepare the disc for removal.' : 'This opens the tray now, exactly like pressing the eject button.'}>
        <Button onClick={() => setEject(false)}>Cancel</Button>
        <Button variant="danger" onClick={() => void confirmEject()}>Eject</Button>
      </Dialog>
    </Card>
  )
}
