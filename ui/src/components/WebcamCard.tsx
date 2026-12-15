import { useEffect, useRef, useState } from 'react'
import { Pause, Play, Video, VideoOff } from 'lucide-react'
import { Card } from './ui'

type View = 'loading' | 'live' | 'capture' | 'unavailable' | 'error' | 'paused'

// The host stream ends after ~22 s by design; reconnect before it lapses.
const RECONNECT_MS = 20000

export function WebcamCard({ streamAvailable, captureActive }: { streamAvailable: boolean; captureActive: boolean }) {
  const [paused, setPaused] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [failed, setFailed] = useState(false)
  const [src, setSrc] = useState<string | null>(null)
  const [hasFrozenFrame, setHasFrozenFrame] = useState(false)
  const image = useRef<HTMLImageElement>(null)
  const frozen = useRef<HTMLCanvasElement>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const wanted = streamAvailable && !captureActive && !paused

  useEffect(() => {
    clearTimeout(timer.current)
    if (!wanted) { setSrc(null); setLoaded(false); return }
    const connect = () => {
      setFailed(false)
      setLoaded(false)
      setSrc(`/api/camera/live?t=${Date.now()}`)
      timer.current = setTimeout(connect, RECONNECT_MS)
    }
    connect()
    const hidden = () => { if (document.hidden) { clearTimeout(timer.current); setSrc(null); setLoaded(false) } else connect() }
    document.addEventListener('visibilitychange', hidden)
    return () => { clearTimeout(timer.current); document.removeEventListener('visibilitychange', hidden) }
  }, [wanted])

  const view: View = paused ? 'paused' : captureActive ? 'capture' : !streamAvailable ? 'unavailable'
    : failed ? 'error' : loaded ? 'live' : 'loading'
  const message: Partial<Record<View, string>> = {
    loading: 'Connecting to camera…', capture: 'Preview paused during disc capture', unavailable: 'Camera preview unavailable',
    error: 'Reconnecting to camera…', paused: 'Preview paused',
  }
  const live = view === 'live' || view === 'loading' || view === 'error'

  const togglePaused = () => {
    if (!paused) setHasFrozenFrame(false)
    if (!paused && frozen.current && image.current?.naturalWidth) {
      // Copy before removing src: pausing must both freeze the visible frame and
      // disconnect the browser preview without touching host camera acquisition.
      frozen.current.width = image.current.naturalWidth
      frozen.current.height = image.current.naturalHeight
      frozen.current.getContext('2d')?.drawImage(image.current, 0, 0)
      setHasFrozenFrame(true)
    }
    setPaused(p => !p)
  }

  return (
    <Card>
      <div className="relative aspect-video w-full bg-page">
        {src && <img key={src} ref={image} src={src} alt="Live camera view of the drive tray" onLoad={() => setLoaded(true)} onError={() => { setLoaded(false); setFailed(true) }}
          className="absolute inset-0 size-full object-contain" />}
        <canvas ref={frozen} aria-label="Paused camera frame" role="img" hidden={!paused || !hasFrozenFrame}
          className="absolute inset-0 size-full object-contain" />
        {message[view] && !(paused && hasFrozenFrame) && (
          <div className="absolute inset-0 grid place-items-center gap-1 text-center text-[13px] text-fg-muted" role="status">
            <div className="grid justify-items-center gap-2">{view === 'unavailable' ? <VideoOff size={22} /> : <Video size={22} />}{message[view]}</div>
          </div>
        )}
      </div>
      <div className="flex items-center justify-between bg-surface px-4 py-2">
        <span className="flex items-center gap-2 text-[14px] text-fg-2"><Video size={16} />{paused ? 'Camera paused' : 'Live camera'}</span>
        <button type="button" onClick={togglePaused} aria-label={paused ? 'Resume camera preview' : 'Pause camera preview'}
          className="grid size-11 place-items-center rounded-btn text-fg-2 hover:bg-interactive">
          {paused ? <Play size={18} /> : <Pause size={18} />}
        </button>
      </div>
      <span className="sr-only">{live ? 'Preview active' : 'Preview inactive'}</span>
    </Card>
  )
}
