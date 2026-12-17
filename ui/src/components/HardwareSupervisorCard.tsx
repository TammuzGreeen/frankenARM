import { Activity, HardDrive } from 'lucide-react'
import type { Status } from '../lib/types'
import { engramEnabledLabel } from '../lib/engram'
import { Card, Light, Pre, Row, TechnicalDetails } from './ui'

const gb = (bytes: number | null | undefined) => (typeof bytes !== 'number' ? 'Unknown' : `${(bytes / 1e9).toFixed(1)} GB`)
const SUPERVISOR_STATE: Record<string, string> = {
  monitoring: 'Monitoring', ready_for_disc: 'Ready for disc', scanning_and_recognizing: 'Scanning', calibrating_empty_tray: 'Calibrating',
  awaiting_empty_tray_reset: 'Awaiting tray reset', disc_detected_settling: 'Disc detected', disc_photo_captured: 'Disc captured',
  tray_closing: 'Tray closing', blocked: 'Blocked', storage_unavailable: 'Storage unavailable', waiting_for_optical_drive: 'No drive',
}
const version = (v?: { commit?: string; tag?: string; dirty?: boolean } | null) => (v?.commit ? `${v.tag ?? v.commit.slice(0, 10)}${v.dirty === false ? '' : ' (modified)'}` : 'unknown')

export function HardwareSupervisorCard({ status }: { status: Status | null }) {
  if (!status) return <Card><p className="p-4 text-[14px] text-fg-muted" role="status">Hardware status unavailable.</p></Card>
  const host = status.host_supervisor
  const healthy = host.heartbeat_current && !['blocked', 'storage_unavailable', 'waiting_for_optical_drive'].includes(host.state)
  const consistent = status.deployment.consistent
  return (
    <Card>
      <div className="px-4 pt-4">
        <h3 className="flex items-center gap-2 text-[15px] font-semibold"><HardDrive size={16} />Hardware</h3>
        <div className="mt-2 divide-y divide-border/0">
          <Row label="Optical drive" value={host.drive ?? 'Not reported'} />
          <Row label="Camera" value={host.camera ? 'Connected' : 'Not reported'} />
          <Row label="Free storage" value={<span className="tnum">{gb(host.free_bytes?.release)}</span>} />
        </div>
      </div>
      <div className="mt-3 border-t border-border px-4 pb-3 pt-4">
        <div className="flex items-center justify-between">
          <h3 className="flex items-center gap-2 text-[15px] font-semibold"><Activity size={16} />Supervisor</h3>
          <Light tone={healthy ? 'ok' : host.heartbeat_current ? 'err' : 'unknown'} label={healthy ? 'Healthy' : host.heartbeat_current ? 'Problem' : 'No heartbeat'} />
        </div>
        <div className="mt-2">
          <Row label="Status" value={SUPERVISOR_STATE[host.state] ?? host.state} />
          <Row label="MakeMKV" value={host.makemkv.startsWith('host-run') ? 'Not verified' : host.makemkv} />
          <Row label="Engram" value={engramEnabledLabel(status.deployment.engram_enabled)} />
          <Row label="Release" value={<span className={consistent ? '' : 'text-err'}>{consistent ? 'Consistent' : 'Services differ'}</span>} />
        </div>
        {status.production_blockers.length > 0 && (
          <ul className="mt-2 grid gap-1 text-[13px] text-wait">{status.production_blockers.map(b => <li key={b}>{b}</li>)}</ul>
        )}
      </div>
      <TechnicalDetails>
        <div className="grid gap-2">
          <Row label="Web / supervisor / camera" value={`${version(status.deployment.web)} · ${version(status.deployment.supervisor)} · ${version(status.deployment.camera)}`} />
          <Row label="Free: detention / state" value={`${gb(host.free_bytes?.detention)} / ${gb(host.free_bytes?.state)}`} />
          <Row label="Recognition profile" value={status.deployment.recognition_profile ?? 'unknown'} />
          <Row label="Vision" value={status.vision} />
          <Row label="Engram" value={`${status.engram ?? 'unknown'}${status.deployment.engram_verify ? ' · verification available' : ''}`} />
          <Row label="Audio" value={status.audio} />
          <Row label="Mode" value={status.mode} />
          <Pre value={status} />
        </div>
      </TechnicalDetails>
    </Card>
  )
}
