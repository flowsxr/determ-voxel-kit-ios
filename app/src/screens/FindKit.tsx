import { useEffect, useRef, useState } from 'react'
import type { FoundKit, KitLink } from '../kit/KitLink'
import { Logo } from '../components/Logo'
import { message } from '../format'
import { Alert, Bluetooth, Signal, Spinner } from '../components/Icons'

export function FindKit({ kit, onPicked, demo, onDemo }: {
  kit: KitLink; onPicked: (k: FoundKit) => Promise<void>; demo?: 'offer' | 'on'; onDemo?: (on: boolean) => void
}) {
  const [found, setFound] = useState<FoundKit[]>([])
  const [scanning, setScanning] = useState(false)
  const [nothing, setNothing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [connecting, setConnecting] = useState<string | null>(null)
  const stop = useRef<(() => void) | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const halt = () => {
    stop.current?.(); stop.current = null
    if (timer.current) clearTimeout(timer.current)
    setScanning(false)
  }
  useEffect(() => halt, [])

  async function find() {
    halt()
    setFound([]); setNothing(false); setError(null); setScanning(true)
    try {
      stop.current = await kit.scan((k) =>
        setFound((list) => [...list.filter((o) => o.id !== k.id), k].sort((a, b) => b.rssi - a.rssi)))
      timer.current = setTimeout(() => setNothing(true), 10_000)
    } catch (e) {
      setScanning(false); setError(message(e))
    }
  }

  async function pick(k: FoundKit) {
    halt(); setError(null); setConnecting(k.id)
    try { await onPicked(k) } catch (e) {
      setError(message(e))
      void kit.disconnect().catch(() => {})       // let it go: otherwise it is retried behind this list, prompting to pair again
    } finally { setConnecting(null) }
  }

  const looking = scanning && found.length === 0 && !nothing
  return (
    <main className="screen find">
      <div className="hero">
        <div className={looking || connecting ? 'beacon on' : 'beacon'}><Logo size={56} /></div>
        <h1>Determ Scan</h1>
        <p className="muted">{demo === 'on' ? 'Demo: a pretend kit, so you can look around.' : 'Power on your kit and keep it close.'}</p>
      </div>

      {found.length > 0 && (
        <ul className="list" aria-label="Kits nearby">
          {found.map((k) => (
            <li key={k.id}>
              <button className="row" onClick={() => pick(k)} disabled={connecting !== null}>
                <span className="name">{k.name}</span>
                {connecting === k.id
                  ? <span className="signal"><Spinner size={16} />Connecting…</span>
                  : <span className="signal"><Signal rssi={k.rssi} />{`${k.rssi} dBm`}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}

      <div className="actions">
        {error && <p className="error" role="alert"><Alert /><span>{error}</span></p>}
        <p className="state" role="status">
          {looking && <><Spinner size={16} />Looking for kits…</>}
          {nothing && found.length === 0 && 'No kit found. Is it powered on?'}
        </p>
        <button className="primary" onClick={find} disabled={connecting !== null}><Bluetooth />Find my kit</button>
        {demo && onDemo && (
          <button className="link" onClick={() => onDemo(demo === 'offer')} disabled={connecting !== null}>
            {demo === 'offer' ? 'Try without a kit' : 'Leave the demo'}
          </button>
        )}
      </div>
    </main>
  )
}
