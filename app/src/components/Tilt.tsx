import { useEffect, useState } from 'react'
import type { KitLink, Quaternion } from '../kit/KitLink'
import { KitModel } from './KitModel'

type Vec = [number, number, number]

/** The kit's attitude, from its accelerometer and gyroscope: a small 3D kit with its axes, drawn over a corner of the
 *  preview, that moves as the real one does. No words: the model is the reading. */
export function Tilt({ kit }: { kit: KitLink }) {
  const [q, setQ] = useState<Quaternion | null>(null)
  useEffect(() => kit.onMotion(setQ), [kit])

  // The model turns with the kit, starting lens-towards-you. There is no compass, so the turn drifts slowly;
  // tapping the model faces it forwards again.
  const model = <KitModel kit={kit} axes fallback={q ? <Bubble up={upOf(q)} /> : null} />
  if (!q) return <div className="tilt">{model}</div>
  const up = upOf(q)
  const degrees = Math.round((Math.acos(Math.max(-1, Math.min(1, up[2]))) * 180) / Math.PI)
  return (
    <div className="tilt" aria-label={`Tilt ${degrees} degrees`} role="group">{model}</div>
  )
}

/** World "up" in the motion sensor's axes: x out of the back of the kit, y out of its right-hand side, z out of the top. */
function upOf([w, x, y, z]: Quaternion): Vec {
  return [2 * (x * z - w * y), 2 * (y * z + w * x), w * w - x * x - y * y + z * z]
}

/** A bubble level, for phones that cannot draw the 3D kit. */
function Bubble({ up }: { up: Vec }) {
  return (
    <div className="bubble-track" aria-hidden="true">
      <div className="bubble" style={{ transform: `translate(${(up[1] * 18).toFixed(1)}px, ${(up[0] * 18).toFixed(1)}px)` }} />
    </div>
  )
}
