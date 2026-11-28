import { useEffect, useRef, useState } from 'react'
import { duration, when } from '../format'
import type { Recording } from '../kit/KitLink'
import { getJson } from '../kit/net'
import { Close, Play, WifiOff } from './Icons'

const RATE = 10                       // pictures a second, unless the kit says otherwise
const time = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`

const Pause = () => (
  <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true"><rect x="4" y="3" width="4" height="14" rx="1" fill="currentColor" /><rect x="12" y="3" width="4" height="14" rx="1" fill="currentColor" /></svg>
)

/** Replays a recording's pictures straight from the kit over Wi-Fi, with a seek bar. The kit streams from any picture
 *  on request; while playing, the bar moves by the clock, since a stream of pictures does not say where it has got to. */
export function Player({ rec, ip, port, onClose }: { rec: Recording; ip: string | null; port: number; onClose: () => void }) {
  const [info, setInfo] = useState({ stills: Math.max(1, Math.round(rec.seconds * RATE)), rate: RATE })
  const [pos, setPos] = useState(0)                 // the picture the bar is on
  const [shown, setShown] = useState(0)             // the picture asked of the kit while paused (trails the bar when dragging)
  const [playing, setPlaying] = useState(true)
  const [from, setFrom] = useState(0)               // where the current run of playing began
  const [run, setRun] = useState(0)
  const [failed, setFailed] = useState(false)
  const began = useRef(Date.now())
  const last = info.stills - 1
  const base = ip ? `http://${ip}:${port}/rec/${rec.name}` : null

  useEffect(() => {                                 // the exact number of pictures, if the kit can be asked
    if (!base) return
    let gone = false
    getJson<{ stills: number; rate: number }>(`${base}/info.json`).then((j) => {
      if (!gone && Number.isInteger(j.stills) && j.stills > 0) setInfo({ stills: j.stills, rate: j.rate > 0 ? j.rate : RATE })
    }).catch(() => { /* the estimate from the recording's length will do */ })
    return () => { gone = true }
  }, [base])

  useEffect(() => {                                 // move the bar while playing, and stop at the end
    if (!playing) return
    const t = setInterval(() => {
      const at = Math.min(last, Math.round(from + ((Date.now() - began.current) / 1000) * info.rate))
      setPos(at)
      if (at >= last) { setPlaying(false); setShown(last) }
    }, 100)
    return () => clearInterval(t)
  }, [playing, from, last, info.rate])

  useEffect(() => {                                 // while dragging, ask for a picture only once the bar rests a moment
    if (playing) return
    const t = setTimeout(() => setShown(pos), 120)
    return () => clearTimeout(t)
  }, [pos, playing])

  function play() {
    const start = pos >= last ? 0 : pos
    began.current = Date.now()
    setFrom(start); setPos(start); setFailed(false); setRun((n) => n + 1); setPlaying(true)
  }
  function pause() { setPlaying(false); setShown(pos) }
  function seek(to: number) { setPlaying(false); setFailed(false); setPos(to) }

  const src = base && (playing ? `${base}/play.mjpg?from=${from}&n=${run}` : `${base}/play.mjpg?from=${shown}&count=1&n=${run}`)
  return (
    <div className="player" role="dialog" aria-modal="true" aria-label="Recording playback">
      <header className="topbar">
        <h1>{duration(rec.seconds)} <span className="muted">{when(rec.name)}</span></h1>
        <button className="close" onClick={onClose}><Close size={18} />Close</button>
      </header>
      <div className="stage">
        {!src || failed ? (
          <div className="preview empty"><span className="ico"><WifiOff /></span><span>Playback needs the kit on the same Wi-Fi as this phone.</span></div>
        ) : (
          <div className="preview">
            <img key={src} className="flipped" alt="Recording playback" src={src} onError={() => setFailed(true)} />
          </div>
        )}
        {src && (
          <div className="seek">
            <button className="icon-btn" aria-label={playing ? 'Pause' : 'Play'} onClick={playing ? pause : play}>{playing ? <Pause /> : <Play size={20} />}</button>
            <input type="range" aria-label="Position" min={0} max={last} step={1} value={pos}
              style={{ ['--fill' as string]: `${last ? (pos / last) * 100 : 0}%` }} onChange={(e) => seek(Number(e.target.value))} />
            <span className="muted num">{`${time(pos / info.rate)} / ${time(info.stills / info.rate)}`}</span>
          </div>
        )}
        <p className="muted">Colour pictures only, at reduced size. The full recording stays on the kit.</p>
      </div>
    </div>
  )
}
