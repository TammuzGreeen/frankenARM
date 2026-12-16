import { useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { buildFacts, CATEGORY_LABEL, toDraft } from '../lib/identity'
import type { Job, Overview } from '../lib/types'
import { Button, cx, Pre } from './ui'
import { TechnicalDetails } from './ui'

const FIELD_LABEL: Record<string, string> = {
  title: 'Title', year: 'Year', edition: 'Edition', series: 'Series', season: 'Season', disc: 'Disc', episodes: 'Episodes',
  artist: 'Artist', album: 'Album', author: 'Author', book: 'Book title', narrator: 'Narrator', performer: 'Performer', part: 'Part',
}
const SOURCE_STATE: Record<string, { text: string; cls: string }> = {
  queued: { text: 'Pending', cls: 'text-fg-muted' }, writing: { text: 'Extracting', cls: 'text-progress' },
  complete: { text: 'Complete', cls: 'text-ok' }, released: { text: 'Published', cls: 'text-ok' },
  failed: { text: 'Failed', cls: 'text-err' }, interrupted: { text: 'Interrupted', cls: 'text-err' },
  deleted: { text: 'Deleted', cls: 'text-fg-muted' },
}
const input = 'min-h-11 w-full rounded-btn border border-border-strong bg-interactive px-3 text-[15px] text-fg placeholder:text-fg-muted'

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return <div className="border-t border-border px-4 py-4"><h3 className="mb-3 text-[15px] font-semibold">{title}</h3>{children}</div>
}

/** Corrections form. Draft is keyed to the job; unsaved edits are never replaced by polling. */
function Corrections({ job, overview, onSaved }: { job: Job; overview: Overview; onSaved: () => void }) {
  const [category, setCategory] = useState(job.category ?? 'movie')
  const [draft, setDraft] = useState<Record<string, string>>(() => toDraft(job.facts))
  const [dirty, setDirty] = useState(false)
  const [state, setState] = useState<{ kind: 'idle' | 'saving' | 'saved' | 'error'; message?: string }>({ kind: 'idle' })
  const fields = overview.fields[category] ?? []

  const factsKey = JSON.stringify([job.category, job.facts])
  useEffect(() => {
    if (!dirty) { setCategory(job.category ?? 'movie'); setDraft(toDraft(job.facts)) }
  }, [factsKey, dirty, job.category, job.facts])

  const save = async () => {
    const { facts, error } = buildFacts(fields, draft)
    if (error) return setState({ kind: 'error', message: error })
    setState({ kind: 'saving' })
    try {
      await api('/api/findings', { json: { cycle: job.id, category, facts } })
      setDirty(false); setState({ kind: 'saved', message: 'Corrections saved' }); onSaved()
    } catch (e) { setState({ kind: 'error', message: e instanceof Error ? e.message : String(e) }) }
  }

  return (
    <form onSubmit={e => { e.preventDefault(); void save() }} className="grid gap-3">
      <label className="grid gap-1 text-[13px] text-fg-2">Category
        <select className={input} value={category} onChange={e => { setCategory(e.target.value as Job['category'] & string); setDirty(true) }}>
          {overview.categories.map(c => <option key={c} value={c}>{CATEGORY_LABEL[c]}</option>)}
        </select>
      </label>
      {fields.map(name => (
        <label key={name} className="grid gap-1 text-[13px] text-fg-2">{FIELD_LABEL[name] ?? name}
          <input className={input} value={draft[name] ?? ''} placeholder={name === 'episodes' ? 'e.g. 1-4, 6' : ''}
            inputMode={['year', 'season', 'disc', 'part'].includes(name) ? 'numeric' : 'text'}
            onChange={e => { setDraft({ ...draft, [name]: e.target.value }); setDirty(true) }} />
        </label>
      ))}
      <div className="flex flex-wrap items-center gap-3">
        <Button type="submit" disabled={job.active || state.kind === 'saving' || !dirty}>{state.kind === 'saving' ? 'Saving…' : 'Save corrections'}</Button>
        {dirty && <span className="text-[13px] text-wait">Unsaved changes</span>}
        {job.active && <span className="text-[13px] text-fg-muted">Available when the disc has finished processing.</span>}
        {state.message && <span role="status" className={cx('text-[13px]', state.kind === 'error' ? 'text-err' : 'text-ok')}>{state.message}</span>}
      </div>
    </form>
  )
}

function Providers({ job }: { job: Job }) {
  const keys = useMemo(() => [...new Set(job.engines.flatMap(e => Object.keys(e.fields)))].filter(k => k !== 'ambiguous'), [job.engines])
  if (!job.engines.length) return <p className="text-[13px] text-fg-muted">{job.recognition_error || 'No provider results recorded.'}</p>
  const shown = (v: unknown) => (v === undefined || v === null || v === '' || String(v).toLowerCase() === 'unknown' ? '—' : Array.isArray(v) ? v.join(', ') : String(v))
  return (
    <div className="grid gap-3">
      {job.engines.map(e => (
        <div key={e.engine + e.model} className="rounded-btn border border-border p-3">
          <div className="text-[14px] font-medium">{e.model.split(':')[0]} <span className="text-fg-muted">· {e.engine}</span></div>
          {e.error ? <p className="mt-1 text-[13px] text-err">No result: {e.error}</p> : (
            <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[13px]">
              {keys.map(k => {
                const values = new Set(job.engines.filter(o => !o.error).map(o => shown(o.fields[k])).filter(v => v !== '—'))
                const conflict = values.size > 1 && shown(e.fields[k]) !== '—'
                return [<dt key={k + 'd'} className="text-fg-muted">{FIELD_LABEL[k] ?? k}</dt>,
                  <dd key={k} className={cx('text-right', conflict && 'text-wait')} title={conflict ? 'Providers disagree' : undefined}>{shown(e.fields[k])}{conflict && ' ≠'}</dd>]
              })}
            </dl>
          )}
        </div>
      ))}
    </div>
  )
}

/** Arms a one-shot partial re-rip: the next inserted disc continues this job if its scan matches. */
function Rerip({ job }: { job: Job }) {
  const [state, setState] = useState<{ kind: 'idle' | 'busy' | 'armed' | 'error'; message?: string }>({ kind: 'idle' })
  if (job.active || job.simulated || !['review', 'interrupted'].includes(job.state) ||
      !job.sources.some(s => s.state === 'failed' || s.state === 'interrupted')) return null
  const arm = async () => {
    setState({ kind: 'busy' })
    try {
      await api('/api/rerip/arm', { json: { cycle: job.id } })
      setState({ kind: 'armed', message: 'Armed for the next inserted disc only (60 minutes), even if that insertion fails early. If its scan matches exactly, only the failed titles are read; otherwise the whole disc is read.' })
    } catch (e) { setState({ kind: 'error', message: e instanceof Error ? e.message : String(e) }) }
  }
  return (
    <div className="mt-3 flex flex-wrap items-center gap-3">
      <Button type="button" onClick={() => void arm()} disabled={state.kind === 'busy'}>Re-rip failed titles</Button>
      {state.message && <span role="status" className={cx('text-[13px]', state.kind === 'error' ? 'text-err' : 'text-ok')}>{state.message}</span>}
    </div>
  )
}

export function JobDetails({ job, overview, onChanged }: { job: Job; overview: Overview; onChanged: () => void }) {
  return (
    <div id={`job-details-${job.id}`}>
      <Group title="Recognition"><Corrections key={job.id} job={job} overview={overview} onSaved={onChanged} /></Group>
      <Group title="Provider results"><Providers job={job} />{job.problem && <p className="mt-3 text-[13px] text-err">{job.problem}</p>}</Group>
      <Group title="Extraction">
        {job.sources.length === 0 ? <p className="text-[13px] text-fg-muted">No titles extracted yet.</p> : (
          <ul className="grid gap-1.5 text-[14px]">
            {job.sources.map(s => {
              const st = SOURCE_STATE[s.state] ?? { text: s.state, cls: 'text-fg-2' }
              return (
                <li key={s.id}>
                  <div className="flex justify-between gap-3"><span className={s.selected ? '' : 'text-fg-muted'}>Title {String(s.id).padStart(2, '0')}{!s.selected && ' · not selected'}</span>
                    <span className={st.cls}>{st.text}{s.state === 'writing' && s.percent !== null ? ` ${Math.round(s.percent)}%` : ''}</span></div>
                  {s.reused_from && <p className="text-[12px] text-fg-muted">Reused, checksum-verified, from earlier job {s.reused_from.slice(0, 8)}</p>}
                  {s.error && <p className="text-[12px] text-err">{s.error}</p>}
                </li>
              )
            })}
          </ul>
        )}
        {!!job.superseded_by?.length && <p className="mt-3 text-[13px] text-wait">Superseded by re-rip job {job.superseded_by.map(c => c.slice(0, 8)).join(', ')}: its reused titles are published from there, not from this job.</p>}
        <Rerip key={job.id} job={job} />
      </Group>
      <TechnicalDetails title="Technical details"><Pre value={{ id: job.id, state: job.state, identity_origin: job.identity_origin, simulated: job.simulated, created_at: job.created_at, sources: job.sources }} />
        <a className="mt-2 inline-block text-progress underline" href={`/api/cycles/${job.id}`} target="_blank" rel="noreferrer">Full cycle record (JSON)</a></TechnicalDetails>
    </div>
  )
}
