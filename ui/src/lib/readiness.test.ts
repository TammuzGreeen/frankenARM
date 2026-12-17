import { describe, expect, it } from 'vitest'
import { currentJob, driveLight, emptyMessage, systemLight } from './readiness'
import type { Job, Status } from './types'

const status = (state: string, over: Partial<Status['host_supervisor']> = {}): Status => ({
  deployment: { consistent: true }, mode: '', production_blockers: [], hardware_armed: true,
  host_supervisor: { state, heartbeat_current: true, drive_ready: true, last_reported_at: 1, last_state_observed_at: 1,
    activity: null, drive: null, camera: null, free_bytes: null, makemkv: '', engram: null, ...over },
  drive: '', camera: '', makemkv: '', audio: '', vision: '', monitor: state, monitor_error: '', operator_action: '',
  camera_stream_available: true, physical_active: false, physical_error: '', last_disc: null,
})
const job = (state: string, extra: Partial<Job> = {}): Job => ({
  id: 'a', state, active: ['captured', 'scanning', 'extracting', 'recognizing'].includes(state), created_at: '',
  category: 'tv', category_pending: false, identity_origin: null, facts: {}, editable_fields: [], photo: null,
  simulated: false, engines: [], recognition_error: '', problem: '', sources: [],
  progress: { percent: null, done: 0, total: null }, published: false, publish_candidate: false, publish_route: 'release-corrected', ...extra,
})

describe('explicit rip_phase from the supervisor', () => {
  it('finished -> Ready without any job inference', () => {
    expect(driveLight(status('completed_or_blocked', { rip_phase: 'finished' }), null)).toMatchObject({ tone: 'ok', label: 'Ready' })
  })
  it('failed -> red, even if the job record looks fine', () => {
    const ok = job('review', { sources: [{ id: 1, state: 'complete', selected: true, percent: 100, error: null }] })
    expect(driveLight(status('monitoring', { rip_phase: 'failed' }), ok).tone).toBe('err')
    expect(driveLight(status('scanning_and_recognizing', { rip_phase: 'failed' }), null).tone).toBe('err')
  })
  it('explicit finished beats a failed-looking job record, and is ignored once a new cycle starts', () => {
    expect(driveLight(status('monitoring', { rip_phase: 'finished' }), job('interrupted')).label).toBe('Ready')
    expect(driveLight(status('awaiting_empty_tray_reset', { rip_phase: 'finished' }), null).label).toBe('Wait — stabilizing')
  })
  it('falls back to inference when the field is absent', () => {
    const done = job('review', { sources: [{ id: 1, state: 'complete', selected: true, percent: 100, error: null }] })
    expect(driveLight(status('monitoring'), done).label).toBe('Ready')
  })
})

describe('current job card', () => {
  const finished = job('review', { sources: [{ id: 1, state: 'complete', selected: true, percent: 100, error: null }] })
  it('hides a finished previous job while the new disc is being read', () => {
    expect(currentJob(status('scanning_and_recognizing'), finished)).toBeNull()
    expect(emptyMessage(status('scanning_and_recognizing'))).toBe('Reading disc…')
  })
  it('still shows the stored job in ordinary states, and an active job during scanning', () => {
    expect(currentJob(status('monitoring'), finished)).toBe(finished)
    const active = job('extracting', { sources: [{ id: 1, state: 'writing', selected: true, percent: 5, error: null }] })
    expect(currentJob(status('scanning_and_recognizing'), active)).toBe(active)
  })
  it('keeps hiding the previous job in pre-cycle states', () => {
    expect(currentJob(status('ready_for_disc'), finished)).toBeNull()
  })
  it('keeps an interrupted job visible during scanning, so the drive light shows the error', () => {
    const interrupted = job('interrupted')
    expect(currentJob(status('scanning_and_recognizing'), interrupted)).toBe(interrupted)
    expect(driveLight(status('scanning_and_recognizing'), interrupted)).toMatchObject({ tone: 'err', label: 'Job interrupted' })
  })
})

describe('drive readiness state machine', () => {
  it.each([
    ['calibrating_empty_tray', 'wait', 'Wait — stabilizing'],
    ['awaiting_empty_tray_reset', 'wait', 'Wait — stabilizing'],
    ['ready_for_disc', 'ok', 'Ready for disc'],
    ['disc_detected_settling', 'wait', 'Wait — capturing'],
    ['disc_photo_captured', 'ok', 'Disc captured'],
    ['blocked', 'err', 'Drive error'],
  ])('%s', (state, tone, label) => {
    expect(driveLight(status(state), null)).toMatchObject({ tone, label })
  })
  it('ripping is yellow only while sources are being written', () => {
    const writing = job('extracting', { sources: [{ id: 1, state: 'writing', selected: true, percent: 5, error: null }] })
    expect(driveLight(status('scanning_and_recognizing'), writing)).toMatchObject({ tone: 'wait', label: 'Ripping' })
  })
  it('ready after a finished rip', () => {
    const done = job('review', { sources: [{ id: 1, state: 'complete', selected: true, percent: 100, error: null }] })
    expect(driveLight(status('monitoring'), done)).toMatchObject({ tone: 'ok', label: 'Ready' })
  })
  it('error takes priority and survives until a new cycle is reported', () => {
    expect(driveLight(status('monitoring'), job('interrupted')).tone).toBe('err')
    expect(driveLight(status('ready_for_disc'), job('interrupted')).tone).toBe('ok')
  })
  it('never green on stale heartbeat or missing drive_ready', () => {
    expect(driveLight(status('ready_for_disc', { heartbeat_current: false }), null).tone).toBe('unknown')
    expect(driveLight(status('ready_for_disc', { drive_ready: false }), null).tone).toBe('unknown')
    expect(driveLight(null, null).tone).toBe('unknown')
  })
  it('system status is independent of drive state and not green when backend is down', () => {
    expect(systemLight(status('scanning_and_recognizing'), true).tone).toBe('ok')
    expect(systemLight(null, false).tone).toBe('err')
    expect(systemLight(status('monitoring', { heartbeat_current: false }), true).tone).toBe('err')
  })
})
