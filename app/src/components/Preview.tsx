import { useEffect, useState } from 'react'
import { message } from '../format'
import type { Exposure, KitLink } from '../kit/KitLink'
import { Cloud } from './Cloud'
import { Sliders, WifiOff } from './Icons'
import { PreviewSettings, type View3d } from './PreviewSettings'
import { Tilt } from './Tilt'

type View = 'colour' | 'depth' | '3d'
const VIEWS: { key: View; label: string }[] = [{ key: 'colour', label: 'Colour' }, { key: 'depth', label: 'Depth' }, { key: '3d', label: '3D' }]
const PICTURES = {
  colour: { path: 'preview.mjpg', alt: 'Live view from the kit' },
  depth: { path: 'depth.mjpg', alt: 'Live depth view from the kit' },
}

interface Props { kit: KitLink; ip: string | null; port: number; exposure: Exposure; disabled: boolean }

/** The kit's live picture (colour, depth, or a 3D point cloud) and the settings that go with it. */
export function Preview({ kit, ip, port, exposure, disabled }: Props) {
  const [view, setView] = useState<View>('colour')
  const [attempt, setAttempt] = useState(0)
  const [failed, setFailed] = useState(false)
  const [view3d, setView3d] = useState<View3d>({ range: 4, pointSize: 3 })
  const [reset, setReset] = useState(0)
  const [settings, setSettings] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => { setFailed(false) }, [ip, attempt, view])
  useEffect(() => {
    if (!failed) return
    const t = setTimeout(() => setAttempt((n) => n + 1), 5000)
    return () => clearTimeout(t)
  }, [failed])

  async function changeExposure(mode: Exposure) {
    setError(null)
    try { await kit.setExposure(mode) } catch (e) { setError(message(e)) }
  }

  return (
    <section className="preview-wrap" aria-label="Live preview">
      <div className="stage">
        {!ip || (failed && view !== '3d') ? (
          <div className={`preview empty ${view === 'depth' ? 'depth' : ''}`}>
            <span className="ico"><WifiOff /></span>
            <span>Preview needs the kit on the same Wi-Fi as this phone</span>
          </div>
        ) : view === '3d' ? (
          <Cloud ip={ip} port={port} range={view3d.range} pointSize={view3d.pointSize} resetSignal={reset} onReset={() => setReset((n) => n + 1)} />
        ) : (
          <div className={`preview ${view}`}>
            {/* The camera is mounted upside down in the kit, so pictures are turned 180 degrees for viewing. Recordings are not changed. */}
            <img key={view} className="flipped" alt={PICTURES[view].alt} src={`http://${ip}:${port}/${PICTURES[view].path}?n=${attempt}`} onError={() => setFailed(true)} />
            <span className="live" aria-hidden="true">Live</span>
          </div>
        )}
        <Tilt kit={kit} />
      </div>
      <div className="toolbar">
        <div className="segmented" role="group" aria-label="Preview">
          {VIEWS.map((x) => (
            <button key={x.key} aria-pressed={view === x.key} onClick={() => setView(x.key)}>{x.label}</button>
          ))}
        </div>
        <button className="icon-btn" aria-label="Preview settings" onClick={() => { setError(null); setSettings(true) }}><Sliders /></button>
      </div>
      {view === 'depth' && <p className="muted legend"><span className="ramp" aria-hidden="true" />Near is warm, far is cool. Black means no reading.</p>}
      {view === '3d' && <p className="muted legend">Drag to turn, pinch to zoom.</p>}
      {settings && (
        <PreviewSettings view3d={view === '3d' ? view3d : null} onView3d={setView3d} exposure={exposure} onExposure={(e) => void changeExposure(e)}
          disabled={disabled} error={error} onClose={() => setSettings(false)} />
      )}
    </section>
  )
}
