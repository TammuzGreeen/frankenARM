import type { Job, Status } from './types'

export type Tone = 'ok' | 'wait' | 'err' | 'unknown'
export interface Light { tone: Tone; label: string; detail?: string }

/** Supervisor monitor states that mean a (new or running) cycle owns the drive. */
const BUSY_RECORDS = ['failed', 'interrupted']

/**
 * System status: authoritative only. Not green merely because the page loaded.
 * `status === null` means /api/status itself is unreachable.
 */
export function systemLight(status: Status | null, reachable: boolean): Light {
  if (!status) return reachable ? { tone: 'unknown', label: 'Loading' } : { tone: 'err', label: 'Backend offline' }
  if (!reachable) return { tone: 'err', label: 'Backend offline' }
  const host = status.host_supervisor
  if (!host.heartbeat_current) return { tone: 'err', label: 'Supervisor offline' }
  if (status.production_blockers.length > 0 || ['blocked', 'storage_unavailable'].includes(host.state))
    return { tone: 'wait', label: 'System degraded', detail: status.production_blockers[0] }
  return { tone: 'ok', label: 'System online' }
}

/**
 * Drive readiness from the supervisor's reported state (monitor-status.json via /api/status),
 * never from timers, webcam visibility, progress percentages or recognition results.
 */
export function driveLight(status: Status | null, job: Job | null): Light {
  if (!status) return { tone: 'unknown', label: 'Drive unknown' }
  const host = status.host_supervisor
  if (!host.heartbeat_current) return { tone: 'unknown', label: 'Drive state unavailable' }
  const jobFailed = job !== null && BUSY_RECORDS.includes(job.state)
  switch (host.state) {
    case 'blocked': return { tone: 'err', label: 'Drive error', detail: status.monitor_error || status.production_blockers[0] }
    case 'storage_unavailable': return { tone: 'err', label: 'Storage unavailable', detail: status.monitor_error }
    case 'waiting_for_optical_drive': return { tone: 'err', label: 'Drive not found' }
    case 'calibrating_empty_tray':
    case 'awaiting_empty_tray_reset': return { tone: 'wait', label: 'Wait — stabilizing' }
    case 'ready_for_disc':
      return host.drive_ready ? { tone: 'ok', label: 'Ready for disc' } : { tone: 'unknown', label: 'Drive state unavailable' }
    case 'disc_detected_settling': return { tone: 'wait', label: 'Wait — capturing' }
    case 'disc_photo_captured':
    case 'tray_closing': return { tone: 'ok', label: 'Disc captured' }
    case 'scanning_and_recognizing':
      if (host.rip_phase === 'failed') return { tone: 'err', label: 'Drive error' }
      if (jobFailed) return { tone: 'err', label: job.state === 'interrupted' ? 'Job interrupted' : 'Drive error' }
      return job?.state === 'extracting' || job?.sources.some(s => ['queued', 'writing'].includes(s.state))
        ? { tone: 'wait', label: 'Ripping' }
        : { tone: 'wait', label: 'Wait — reading disc' }
    case 'diagnostic_photography': return { tone: 'wait', label: 'Diagnostic photo' }
    default: // monitoring, completed_or_blocked, tray_manual_close, not running
      // Explicit supervisor statement first; inference below only for supervisors that predate it.
      if (host.rip_phase === 'failed') return { tone: 'err', label: 'Drive error', detail: status.last_disc?.reason }
      if (host.rip_phase === 'finished') return { tone: 'ok', label: 'Ready' }
      if (jobFailed) return { tone: 'err', label: job.state === 'interrupted' ? 'Job interrupted' : 'Drive error' }
      if (host.state === 'completed_or_blocked' && status.last_disc && status.last_disc.outcome !== 'extracted')
        return { tone: 'err', label: 'Drive error', detail: status.last_disc.reason }
      if (job && !job.active && ['review', 'done'].includes(job.state) && job.sources.some(s => s.state === 'complete' || s.state === 'released'))
        return { tone: 'ok', label: 'Ready' }
      return { tone: 'unknown', label: host.state === 'tray_manual_close' ? 'Close tray' : 'Idle' }
  }
}

export type ProgressTone = 'active' | 'done' | 'err' | 'idle'

export function progressView(job: Job | null): { tone: ProgressTone; percent: number | null; label: string } {
  if (!job) return { tone: 'idle', percent: 0, label: 'Idle' }
  const { percent } = job.progress
  if (BUSY_RECORDS.includes(job.state)) return { tone: 'err', percent, label: job.state === 'interrupted' ? 'Interrupted' : 'Failed' }
  if (job.sources.some(s => s.state === 'failed')) return { tone: 'err', percent, label: 'Extraction failed' }
  if (job.active) {
    const extracting = job.state === 'extracting' || job.sources.some(s => ['queued', 'writing'].includes(s.state))
    return { tone: 'active', percent, label: extracting ? 'Extracting' : 'Recognizing' }
  }
  const total = job.progress.total
  if (total !== null && job.progress.done === total && total > 0) return { tone: 'done', percent: 100, label: 'Extraction complete' }
  return { tone: 'idle', percent, label: job.state === 'review' ? 'Needs review' : 'Idle' }
}

const PRE_CYCLE = ['calibrating_empty_tray', 'awaiting_empty_tray_reset', 'ready_for_disc', 'disc_detected_settling', 'disc_photo_captured', 'tray_closing']

/**
 * A stored cycle is the *current* disc only if the supervisor is not reporting a new
 * pre-cycle phase; otherwise the previous disc's identity must not be shown for the new one.
 * While scanning, a finished (non-active) cycle is treated as the previous disc and hidden,
 * but failed/interrupted cycles stay visible so an error on the new disc is never masked.
 */
export function currentJob(status: Status | null, job: Job | null): Job | null {
  if (!job || !status) return null
  if (job.active) return job
  const state = status.host_supervisor.state
  if (PRE_CYCLE.includes(state)) return null
  if (state === 'scanning_and_recognizing' && !BUSY_RECORDS.includes(job.state)) return null
  return job
}

export function emptyMessage(status: Status | null): string {
  switch (status?.host_supervisor.state) {
    case 'calibrating_empty_tray':
    case 'awaiting_empty_tray_reset': return 'Stabilizing empty tray image.'
    case 'disc_detected_settling': return 'Capturing disc image…'
    case 'scanning_and_recognizing': return 'Reading disc…'
    default: return 'Waiting for disc'
  }
}
