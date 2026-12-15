import type { Light as LightValue } from '../lib/readiness'
import { Light } from './ui'

export function StatusRow({ system, drive }: { system: LightValue; drive: LightValue }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2" aria-label="Status">
      <Light {...system} />
      <Light {...drive} />
    </div>
  )
}
