import { useState } from 'react'
import { api } from '../lib/api'
import type { Status } from '../lib/types'
import { Button, Card, cx } from './ui'
import { WebcamCard } from './WebcamCard'

const input = 'min-h-11 w-full rounded-btn border border-border-strong bg-interactive px-3 text-[15px]'
const CATS = ['movie', 'tv', 'music', 'audiobook']
type Msg = { text: string; bad?: boolean } | null
const Note = ({ m }: { m: Msg }) => (m ? <p role="status" className={cx('text-[13px]', m.bad ? 'text-err' : 'text-fg-2')}>{m.text}</p> : null)
const sleep = (ms: number) => new Promise(r => setTimeout(r, ms))

export function ToolsView({ status, onChanged }: { status: Status | null; onChanged: () => void }) {
  const [simCat, setSimCat] = useState('movie')
  const [simMsg, setSimMsg] = useState<Msg>(null)
  const [physCat, setPhysCat] = useState('movie')
  const [snapshot, setSnapshot] = useState<{ id: string; url: string } | null>(null)
  const [physMsg, setPhysMsg] = useState<Msg>(null)
  const [capturing, setCapturing] = useState(false)
  const armed = status?.hardware_armed === true
  const active = status?.physical_active === true

  const act = async (set: (m: Msg) => void, fn: () => Promise<string>) => {
    try { set({ text: await fn() }); onChanged() } catch (e) { set({ text: e instanceof Error ? e.message : String(e), bad: true }) }
  }
  const photo = async () => {
    setCapturing(true)  // closes the preview so the host can capture
    try {
      await sleep(1200)
      await act(setPhysMsg, async () => {
        const r = await api<{ snapshot: string; url: string }>('/api/physical/photo', { json: {} })
        setSnapshot({ id: r.snapshot, url: r.url })
        return `Retained photo ${r.snapshot}; confirm it shows the intended disc before closing the tray.`
      })
    } finally { setCapturing(false) }
  }
  return (
    <div className="grid gap-4">
      <Card className="p-4">
        <h3 className="text-[15px] font-semibold">Controlled simulation</h3>
        <p className="mt-1 text-[13px] text-fg-muted">Creates short synthetic, detained outputs; does not open the drive.</p>
        <div className="mt-3 flex flex-wrap gap-2">
          <select aria-label="Simulation category" className={cx(input, 'w-40')} value={simCat} onChange={e => setSimCat(e.target.value)}>{CATS.map(c => <option key={c}>{c}</option>)}</select>
          <Button onClick={() => void act(setSimMsg, async () => { await api('/api/simulate', { json: { category: simCat } }); return 'Synthetic cycle started.' })}>Run simulation</Button>
        </div>
        <p className="mt-2 text-[13px] text-fg-2">{status?.simulations_active ? 'Synthetic cycle running…' : 'No simulation running'}</p>
        <Note m={simMsg} />
      </Card>
      {armed ? (
        <>
          <WebcamCard streamAvailable={status?.camera_stream_available ?? false} captureActive={active || capturing} />
          <Card className="p-4">
            <h3 className="text-[15px] font-semibold">Supervised physical rip</h3>
            <p className="mt-1 text-[13px] text-fg-muted">Hardware access requires separately qualified host configuration. Unresolved files stay detained.</p>
            <div className="mt-3 grid gap-3">
              <Button disabled={capturing || active} onClick={() => void photo()}>Capture disc photo while tray is open</Button>
              {snapshot && <img src={snapshot.url} alt="Captured disc photograph" className="w-full rounded-btn" />}
              <label className="grid gap-1 text-[13px] text-fg-2">Disc category
                <select className={input} value={physCat} onChange={e => setPhysCat(e.target.value)}>{CATS.map(c => <option key={c}>{c}</option>)}</select></label>
              <div className="flex flex-wrap gap-2">
                <Button variant="primary" disabled={active} onClick={() => void act(setPhysMsg, async () => {
                  await api('/api/physical/start', { json: { category: physCat, ...(snapshot ? { snapshot: snapshot.id } : {}) } })
                  setSnapshot(null); return 'Physical rip requested; outputs remain detained unless fully qualified.'
                })}>Start rip after tray closes</Button>
                <Button variant="danger" disabled={!active} onClick={() => void act(setPhysMsg, async () => {
                  await api('/api/physical/cancel', { json: {} }); return 'Cancellation requested; incomplete outputs remain detained.'
                })}>Cancel rip</Button>
              </div>
              <Note m={physMsg} />
              <p className="text-[13px] text-fg-2">{status?.physical_error || (active ? 'Physical job in progress' : '')}</p>
            </div>
          </Card>
        </>
      ) : <p className="text-[13px] text-fg-muted">Physical rip controls appear only when host hardware is armed.</p>}
    </div>
  )
}
