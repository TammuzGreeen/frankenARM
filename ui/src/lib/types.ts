// Typed shapes of the existing UARM API (GET /api/status, GET /api/ui/overview).
export type Category = 'movie' | 'tv' | 'music' | 'audiobook'

export interface HostSupervisor {
  state: string
  heartbeat_current: boolean
  drive_ready: boolean
  last_reported_at: number | null
  last_state_observed_at: number | null
  activity: string | null
  /** Supervisor-reported cycle phase; absent on older supervisors (readiness then infers). */
  rip_phase?: 'processing' | 'finished' | 'failed' | null
  drive: string | null
  camera: string | null
  free_bytes: { detention?: number | null; release?: number | null; state?: number | null } | null
  makemkv: string
  engram: unknown
}

export interface Deployment {
  consistent: boolean
  web?: Version | null
  supervisor?: Version | null
  camera?: Version | null
  recognition_profile?: string | null
  engram_enabled?: boolean | null
  /** Host supervisor offers on-demand Engram verification (UARM_ENGRAM_VERIFY). */
  engram_verify?: boolean | null
}
export interface Version { commit?: string; tag?: string; dirty?: boolean }

export interface Status {
  deployment: Deployment
  mode: string
  production_blockers: string[]
  hardware_armed: boolean
  host_supervisor: HostSupervisor
  drive: string
  camera: string
  makemkv: string
  /** Web's summary of Engram, e.g. 'disabled on host supervisor'. */
  engram?: string
  audio: string
  vision: string
  monitor: string
  monitor_error: string
  operator_action: string
  camera_stream_available: boolean
  physical_active: boolean
  physical_error: string
  tray?: unknown
  simulations_active?: number
  last_disc: { outcome: string; reason?: string; at?: number } | null
}

export interface SourceRow {
  id: number
  state: string
  selected: boolean
  percent: number | null
  error: string | null
  /** Earlier cycle whose checksum-verified output this re-rip reused. */
  reused_from?: string | null
}
export interface Engine { engine: string; model: string; error: string; fields: Record<string, unknown> }

export interface Job {
  id: string
  state: string
  active: boolean
  created_at: string
  category: Category | null
  category_pending: boolean
  identity_origin: 'operator' | 'catalogue' | 'recognition' | null
  facts: Record<string, unknown>
  editable_fields: string[]
  photo: string | null
  simulated: boolean
  engines: Engine[]
  recognition_error: string
  problem: string
  sources: SourceRow[]
  /** Later partial re-rip jobs that reused this job's outputs; those publish them. */
  superseded_by?: string[]
  progress: { percent: number | null; done: number; total: number | null }
  published: boolean
  publish_candidate: boolean
  publish_route: 'publish-all' | 'release-corrected'
}

export interface ReripArmed {
  id: string; cycle: string; at: number; expires_at: number; label: string | null; titles: number[]
}
export interface Overview {
  job: Job | null
  /** Armed partial re-rip the next inserted disc continues, if any. */
  rerip?: ReripArmed | null
  categories: Category[]
  fields: Record<Category, string[]>
}
