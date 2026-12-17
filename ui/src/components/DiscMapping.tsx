import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import {
  buildAssignments, verdictView, verifyView,
  type Assignment, type MappingRow, type Proposal, type RowDraft,
} from '../lib/engram'
import { Button, cx } from './ui'

const input = 'min-h-11 rounded-btn border border-border-strong bg-interactive px-3 text-[15px] text-fg placeholder:text-fg-muted'
const TONE = { ok: 'text-ok', err: 'text-err', muted: 'text-fg-muted' }
type Typed = { series: string; season: string; disc: string }
const minutes = (s?: number) => Math.round((s ?? 0) / 60)

export function EngramVerdict({ verdict }: { verdict: MappingRow['engram'] }) {
  const v = verdictView(verdict)
  return v ? <strong className={cx('text-[13px]', TONE[v.tone])} data-testid="engram-verdict">{v.text}</strong> : null
}

/** Engram's independent episode check, shown beside the proposal; it never publishes. */
function VerifyLine({ cycle, proposal, onQueued }: { cycle: string; proposal: Proposal; onQueued: () => void }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const v = verifyView(proposal.engram, proposal.engram_verify_available === true)
  const click = async () => {
    setBusy(true); setError('')
    try { await api('/api/engram/verify', { json: { cycle } }); onQueued() }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  return (
    <p className={cx('text-[13px]', v.bad ? 'text-err' : 'text-fg-muted')} data-testid="engram-verify">
      {v.text}{v.notEnabled && ' Engram verification is not enabled on the host.'}{' '}
      {v.canVerify && <Button disabled={busy} onClick={() => void click()}>{v.again ? 'Verify with Engram again' : 'Verify with Engram'}</Button>}
      {error && <span className="text-err"> {error}</span>}
    </p>
  )
}

function Form({ cycle, proposal, typed, onTyped, onReload, onConfirmed }: {
  cycle: string; proposal: Proposal; typed: Typed; onTyped: (k: keyof Typed, v: string) => void
  onReload: () => void; onConfirmed: (text: string) => void
}) {
  const disc = proposal.disc ?? {}
  const confirmed = proposal.confirmed
  const [fields, setFields] = useState<Typed>({
    series: typed.series || (disc.series ?? ''), season: typed.season || String(disc.season ?? ''), disc: typed.disc || String(disc.disc ?? ''),
  })
  const rows: MappingRow[] = proposal.rows.length ? proposal.rows
    : confirmed?.assignments.filter(a => a.kind !== 'extra') ?? proposal.playlists.map(p => ({ ...p, title: '', number: null, versions: {} }))
  const [drafts, setDrafts] = useState<Record<string, RowDraft>>(() => Object.fromEntries(rows.map(r => [r.playlist, {
    title: r.title ?? '', number: r.number == null ? '' : String(r.number),
    versions: Object.fromEntries(r.sources.map(s => [String(s), r.versions?.[String(s)] ?? 'unverified'])),
  }])))
  const extraRows = (confirmed?.assignments.filter(a => a.kind === 'extra') ?? proposal.extra_rows ?? []).map(r => ({ title: r.title ?? '', sources: r.sources }))
  const [extras, setExtras] = useState<string[]>(() => extraRows.map(r => (r.sources.length ? JSON.stringify(r.sources) : '')))
  const [override, setOverride] = useState(false)
  const [message, setMessage] = useState({ text: '', bad: false })
  const [busy, setBusy] = useState(false)
  const disagrees = rows.some(r => r.engram?.verdict === 'disagree')
  const patch = (playlist: string, change: Partial<RowDraft>) => setDrafts(d => ({ ...d, [playlist]: { ...d[playlist]!, ...change } }))

  const submit = async () => {
    setBusy(true)
    try {
      const assignments: Assignment[] = buildAssignments(rows, drafts, extraRows.map((row, i) => ({ row, source: extras[i] ?? '' })))
      const saved = await api<{ identities?: { saved: unknown[]; skipped: { source_id: number; reason: string }[] } }>('/api/disc-mapping/confirm', {
        json: { cycle, series: fields.series.trim(), season: Number(fields.season), disc: Number(fields.disc), assignments, ...(override ? { override_engram: true } : {}) },
      })
      const ids = saved?.identities ?? { saved: [], skipped: [] }
      onConfirmed(`Disc contents confirmed. Saved the identity of ${ids.saved.length} title(s)` +
        (ids.skipped.length ? `; ${ids.skipped.length} not saved (${ids.skipped.map(s => `source ${s.source_id}: ${s.reason}`).join('; ')})` : '') +
        '. Nothing is published until you click Release and publish.')
    } catch (e) { setMessage({ text: e instanceof Error ? e.message : String(e), bad: true }) } finally { setBusy(false) }
  }

  return (
    <form className="grid gap-3" onSubmit={e => { e.preventDefault(); void submit() }}>
      <div className="grid gap-2 sm:grid-cols-3">
        {(['series', 'season', 'disc'] as const).map(k => (
          <label key={k} className="grid gap-1 text-[13px] text-fg-2">{k[0]!.toUpperCase() + k.slice(1)}
            <input className={cx(input, 'w-full')} value={fields[k]} autoComplete="off" inputMode={k === 'series' ? 'text' : 'numeric'}
              onChange={e => setFields({ ...fields, [k]: e.target.value })}
              onBlur={() => { if (fields[k].trim() !== typed[k] && fields[k].trim() !== String((disc as Record<string, unknown>)[k] ?? '')) onTyped(k, fields[k].trim()) }} />
          </label>
        ))}
      </div>
      {proposal.note && <p className={cx('text-[13px]', proposal.status === 'proposed' ? 'text-fg-muted' : 'text-err')}>{proposal.note}</p>}
      {proposal.source && <p className="text-[13px] text-fg-muted">Proposal from {proposal.source.kind} {proposal.source.reference_id}{proposal.source.url ? ' · ' + proposal.source.url : ''}. Not verified against this disc.</p>}
      <VerifyLine cycle={cycle} proposal={proposal} onQueued={() => { onConfirmed('Engram verification queued. It copies one angle per playlist and can take a while; nothing is published.'); onReload() }} />
      {rows.map(r => {
        const d = drafts[r.playlist]!
        return (
          <div key={r.playlist} className="grid gap-2 rounded-btn border border-border p-3 text-[13px]" data-testid="mapping-row">
            <div className="flex flex-wrap items-baseline gap-2">
              <span>{r.playlist} · sources {r.sources.join('/')} · {minutes(r.duration_seconds)} min</span>
              {proposal.order_basis === 'positional_guess' && <strong className="text-err">Guessed episode order — check this playlist against the disc before confirming.</strong>}
              <EngramVerdict verdict={r.engram} />
            </div>
            <div className="flex flex-wrap gap-2">
              <input className={cx(input, 'min-w-0 flex-1')} placeholder="Episode title" aria-label={`Episode title for ${r.playlist}`} value={d.title} onChange={e => patch(r.playlist, { title: e.target.value })} />
              <input className={cx(input, 'w-28')} type="number" min={1} placeholder="Episode no." aria-label={`Episode number for ${r.playlist}`} value={d.number} onChange={e => patch(r.playlist, { number: e.target.value })} />
              {r.sources.map(s => (
                <select key={s} className={input} title={`Angle ${s}`} aria-label={`Angle ${s} of ${r.playlist}`} value={d.versions[String(s)]}
                  onChange={e => patch(r.playlist, { versions: { ...d.versions, [String(s)]: e.target.value } })}>
                  {proposal.versions.map(v => <option key={v}>{v}</option>)}</select>
              ))}
            </div>
          </div>
        )
      })}
      {extraRows.map((row, i) => (
        <label key={row.title + i} className="grid gap-1 text-[13px] text-fg-2">Special / extra: {row.title}
          <select className={input} title={`Source for ${row.title}`} value={extras[i] ?? ''} onChange={e => setExtras(x => x.map((v, j) => (j === i ? e.target.value : v)))}>
            <option value="">Unassigned — select a scanned source</option>
            {(proposal.scanned_playlists ?? []).map(p => <option key={p.playlist} value={JSON.stringify(p.sources)}>{p.playlist} · sources {p.sources.join('/')} · {minutes(p.duration_seconds)} min</option>)}
          </select></label>
      ))}
      {extraRows.length > 0 && <p className="text-[13px] text-fg-muted">Unassigned specials are not saved. Select their source to include them in this confirmation.</p>}
      {disagrees && (
        <label className="flex items-center gap-2 text-[13px] text-err">
          <input type="checkbox" checked={override} onChange={e => setOverride(e.target.checked)} />
          Confirm despite Engram disagreement (I checked these playlists myself)</label>
      )}
      <div><Button type="submit" disabled={busy}>{confirmed ? 'Confirm again' : 'Confirm episodes'}</Button></div>
      <p role="status" className={cx('text-[13px]', message.bad ? 'text-err' : 'text-fg-muted')}>
        {message.text || (confirmed ? `Confirmed ${new Date(confirmed.at).toLocaleString()}. Episode numbers are needed before a title can be published.`
          : 'Confirming saves each finished title\'s identity (series, season, episode, version). It does not publish; Release and publish does.')}</p>
    </form>
  )
}

/** Disc contents: proposal from the catalogue/Engram; nothing is saved until one confirmation. */
export function DiscMapping({ cycle, confirmedBefore, onChanged }: { cycle: string; confirmedBefore: boolean; onChanged: () => void }) {
  const [open, setOpen] = useState(!confirmedBefore)
  const [typed, setTyped] = useState<Typed>({ series: '', season: '', disc: '' })
  const [loaded, setLoaded] = useState<{ proposal: Proposal; seq: number } | null>(null)
  const proposal = loaded?.proposal ?? null
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [nonce, setNonce] = useState(0)
  const load = useCallback(async () => {
    const q = new URLSearchParams({ cycle })
    for (const [k, v] of Object.entries(typed)) if (v) q.set(k, v)
    try { const p = await api<Proposal>('/api/disc-mapping?' + q); setLoaded(l => ({ proposal: p, seq: (l?.seq ?? 0) + 1 })); setError('') }
    catch (e) { setLoaded(null); setError(e instanceof Error ? e.message : String(e)) }
  }, [cycle, typed])
  useEffect(() => { if (open) void load() }, [open, load, nonce])
  return (
    <details open={open} onToggle={e => setOpen(e.currentTarget.open)} className="mt-4" data-testid="disc-mapping">
      <summary className="min-h-8 cursor-pointer text-[14px] font-medium">{confirmedBefore ? 'Disc contents (confirmed by you)' : 'Disc contents: confirm episodes'}</summary>
      <div className="mt-2 grid gap-2">
        {error && <p role="alert" className="text-[13px] text-err">{error}</p>}
        {notice && <p role="status" className="text-[13px] text-ok">{notice}</p>}
        {proposal && (
          <Form key={loaded?.seq} cycle={cycle} proposal={proposal} typed={typed}
            onTyped={(k, v) => setTyped(t => ({ ...t, [k]: v }))} onReload={() => setNonce(n => n + 1)}
            onConfirmed={text => { setNotice(text); setNonce(n => n + 1); onChanged() }} />
        )}
      </div>
    </details>
  )
}
