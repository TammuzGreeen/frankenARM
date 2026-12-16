import { useState } from 'react'
import { api } from './lib/api'
import { currentJob, driveLight, systemLight } from './lib/readiness'
import type { Overview, Status } from './lib/types'
import { usePoll } from './lib/poll'
import { AppHeader } from './components/AppHeader'
import { CurrentJobCard } from './components/CurrentJobCard'
import { HardwareSupervisorCard } from './components/HardwareSupervisorCard'
import { SettingsView } from './components/SettingsView'
import { StatusRow } from './components/StatusRow'
import { WebcamCard } from './components/WebcamCard'
import { ReripBanner } from './components/Rerip'

export function App() {
  const [settings, setSettings] = useState(false)
  const statusPoll = usePoll(() => api<Status>('/api/status'), 2000)
  const overviewPoll = usePoll(() => api<Overview>('/api/ui/overview'), 2000)
  // A failed poll must never keep showing the last good (possibly green) state.
  const status = statusPoll.reachable ? statusPoll.data : null
  const overview = overviewPoll.reachable ? overviewPoll.data : null
  const job = currentJob(status, overview?.job ?? null)
  const reload = () => { statusPoll.reload(); overviewPoll.reload() }

  return (
    <div className="mx-auto grid w-full max-w-[1100px] gap-4 px-4 pb-10 pt-[max(env(safe-area-inset-top),12px)]">
      <AppHeader settingsOpen={settings} onToggle={() => setSettings(s => !s)} />
      <StatusRow system={systemLight(status, statusPoll.reachable)}
        drive={driveLight(status, job)} />
      {overview?.rerip && <ReripBanner armed={overview.rerip} onChanged={reload} />}
      {settings ? <SettingsView status={status} onChanged={reload} /> : (
        <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <div className="grid gap-4">
            <WebcamCard streamAvailable={status?.camera_stream_available ?? false} captureActive={status?.physical_active ?? false} />
            <div className="hidden lg:block"><HardwareSupervisorCard status={status} /></div>
          </div>
          <div className="grid gap-4">
            <CurrentJobCard status={status} job={job} overview={overview} onChanged={reload} />
            <div className="lg:hidden"><HardwareSupervisorCard status={status} /></div>
          </div>
        </div>
      )}
      {statusPoll.error && <p role="alert" className="text-[13px] text-err">Backend unreachable: {statusPoll.error}</p>}
    </div>
  )
}
