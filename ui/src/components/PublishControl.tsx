import { useState } from 'react'
import { api } from '../lib/api'
import type { Job } from '../lib/types'
import { Button, cx } from './ui'

export function PublishControl({ job, onChanged }: { job: Job; onChanged: () => void }) {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ text: string; bad: boolean } | null>(null)
  const go = async () => {
    if (busy) return
    setBusy(true)
    try {
      if (job.publish_route === 'publish-all') {
        const r = await api<{ queued: unknown[]; refused: { source_id: number; reason: string }[] }>('/api/manual/publish-all',
          { json: { cycle: job.id, category: job.category, facts: job.facts } })
        setNote({ text: `${r.queued.length} tracks queued for the host to verify.${r.refused.map(i => ` Track ${i.source_id}: ${i.reason}.`).join('')}`, bad: r.refused.length > 0 })
      } else {
        const r = await api<{ items: { source_id: number; state: string; reason?: string }[] }>('/api/manual/release-corrected', { json: { cycle: job.id } })
        setNote({ text: r.items.map(i => `Title ${i.source_id}: ${i.state}${i.reason ? ` — ${i.reason}` : ''}`).join('; '), bad: r.items.some(i => ['failed', 'refused'].includes(i.state)) })
      }
      onChanged()
    } catch (e) { setNote({ text: e instanceof Error ? e.message : String(e), bad: true }) } finally { setBusy(false) }
  }
  return (
    <div className="grid gap-1">
      <Button variant="primary" disabled={!job.publish_candidate || busy} onClick={() => void go()}>{busy ? 'Requesting…' : 'Release and publish'}</Button>
      {note && <p role="status" className={cx('text-[13px]', note.bad ? 'text-err' : 'text-fg-2')}>{note.text} Queued is not published; check each file.</p>}
    </div>
  )
}
