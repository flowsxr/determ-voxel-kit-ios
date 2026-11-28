import { useId } from 'react'
import type { Exposure } from '../kit/KitLink'
import { Alert } from './Icons'
import { Sheet } from './Sheet'

export interface View3d { range: number; pointSize: number }
const EXPOSURES: { value: Exposure; label: string }[] = [
  { value: 'auto', label: 'Auto' }, { value: '10', label: '10 ms' }, { value: '5', label: '5 ms' }, { value: '2.5', label: '2.5 ms' },
]

interface Props {
  view3d: View3d | null                       // null outside the 3D view: its sliders are left out
  onView3d: (v: View3d) => void
  exposure: Exposure                          // what the kit reports
  onExposure: (e: Exposure) => void
  disabled: boolean
  error: string | null
  onClose: () => void
}

/** The bottom sheet opened from the sliders button on the preview: 3D range and point size, and the camera's exposure. */
export function PreviewSettings({ view3d, onView3d, exposure, onExposure, disabled, error, onClose }: Props) {
  return (
    <Sheet title="Preview settings" onClose={onClose}>
      {view3d && (
        <>
          <Slider label="Range" unit="m" min={1} max={7} step={0.5} value={view3d.range} onChange={(range) => onView3d({ ...view3d, range })}
            hint="How far the 3D view reaches. Anything beyond is left out." ticks={['1 m', '4 m', '7 m']} />
          <Slider label="Point size" unit="px" min={1} max={6} step={0.5} value={view3d.pointSize} onChange={(pointSize) => onView3d({ ...view3d, pointSize })}
            ticks={['Fine', 'Bold']} />
        </>
      )}
      <div className="field">
        <span className="label" id="exp-label">Exposure</span>
        <div className="segmented" role="radiogroup" aria-labelledby="exp-label">
          {EXPOSURES.map((e) => (
            <button key={e.value} role="radio" aria-checked={exposure === e.value} disabled={disabled} onClick={() => onExposure(e.value)}>{e.label}</button>
          ))}
        </div>
        <span className="hint">Shorter keeps walking shots sharp. Use it in bright rooms.</span>
        {error && <p className="error" role="alert"><Alert /><span>{error}</span></p>}
      </div>
    </Sheet>
  )
}

function Slider({ label, unit, min, max, step, value, onChange, hint, ticks }: {
  label: string; unit: string; min: number; max: number; step: number; value: number; onChange: (v: number) => void; hint?: string; ticks?: string[]
}) {
  const id = useId()
  const fill = `${((value - min) / (max - min)) * 100}%`
  return (
    <div className="field">
      <label className="label" htmlFor={id}>{label}<span className="num">{value} {unit}</span></label>
      <input id={id} type="range" min={min} max={max} step={step} value={value} style={{ ['--fill' as string]: fill }}
        onChange={(e) => onChange(Number(e.target.value))} />
      {ticks && <div className="ticks" aria-hidden="true">{ticks.map((t) => <span key={t}>{t}</span>)}</div>}
      {hint && <span className="hint">{hint}</span>}
    </div>
  )
}
