import { useCallback, useEffect, useState } from 'react'
import type { KitLink, WifiNetwork } from '../kit/KitLink'
import { message } from '../format'
import { Alert, Signal, Spinner, Wifi } from '../components/Icons'

/** What is being asked for: nothing yet, the password of a listed network, or a network typed by hand. */
type Asking = null | { ssid: string } | 'other'

const NOTE = { open: 'no password', password: 'needs a password', login: 'needs a username, not supported' }

/** Puts the kit on Wi-Fi. Networks the kit remembers join with one tap; a new one asks only for its password. */
/** The kit tries a network by itself for three minutes; a little after that with no news, it has given up. */
const GIVE_UP_MS = 200_000

export function WifiForm({ kit, disabled, onJoined }: { kit: KitLink; disabled: boolean; onJoined?: () => void }) {
  const [networks, setNetworks] = useState<WifiNetwork[] | null>(null)
  const [looking, setLooking] = useState(false)
  const [asking, setAsking] = useState<Asking>(null)
  const [ssid, setSsid] = useState('')
  const [password, setPassword] = useState('')
  const [joining, setJoining] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [waiting, setWaiting] = useState<string | null>(null)      // a network the kit is still trying to get onto

  const look = useCallback(async () => {
    setLooking(true); setError(null)
    try { setNetworks(await kit.wifiNetworks()) } catch (e) { setError(message(e)) } finally { setLooking(false) }
  }, [kit])
  useEffect(() => { if (!disabled) void look() }, [disabled, look])

  async function join(name: string, pass?: string) {
    setJoining(name); setError(null)
    setWaiting(null)
    try { if (await kit.wifiJoin(name, pass)) onJoined?.(); else { setWaiting(name); setAsking(null) } } catch (e) {
      setError(message(e))
      if (pass === undefined) { setAsking({ ssid: name }); setPassword('') }     // the kit could not get on without one: ask
    } finally { setJoining(null) }
  }

  useEffect(() => {
    if (!waiting) return
    const t = setTimeout(() => {
      setWaiting(null)
      setError(`The kit could not get onto ${waiting}. Check that the network is on and in range, then try again.`)
    }, GIVE_UP_MS)
    return () => clearTimeout(t)
  }, [waiting])

  function pick(n: WifiNetwork) {
    if (n.known || n.kind === 'open') void join(n.ssid)
    else { setAsking({ ssid: n.ssid }); setPassword(''); setError(null) }
  }

  function submit(e: React.FormEvent) {
    e.preventDefault()
    void join(asking === 'other' ? ssid : (asking as { ssid: string }).ssid, password)
  }

  const busy = disabled || joining !== null
  return (
    <section className="card wifi" aria-label="Wi-Fi">
      <div className="head">
        <span className="ico"><Wifi /></span>
        <div>
          <h3>Connect the kit to Wi-Fi</h3>
          <p className="muted">Pick the Wi-Fi this phone is on, or this phone when it is sharing its connection.</p>
        </div>
      </div>

      {asking === null ? (
        <>
          {networks === null && looking && <p className="camera-state" role="status"><Spinner />Looking for networks…</p>}
          {networks !== null && networks.length === 0 && <p className="muted">The kit sees no networks.</p>}
          {networks !== null && networks.length > 0 && (
            <ul className="inset nets">
              {networks.map((n) => {
                const label = n.known ? `Join ${n.ssid}, saved on the kit` : n.kind === 'open' ? `Join ${n.ssid}, no password` : `${n.ssid}, ${NOTE[n.kind]}`
                return (
                  <li key={n.ssid}>
                    <button className="net" aria-label={label} disabled={busy || (n.kind === 'login' && !n.known)} onClick={() => pick(n)}>
                      <span className="what">
                        <span>{n.ssid}</span>
                        <span className="muted">{n.known ? (n.signal > 0 ? 'Saved on the kit' : 'Saved on the kit, not in range') : NOTE[n.kind]}</span>
                      </span>
                      {joining === n.ssid ? <span className="signal"><Spinner size={16} />Joining…</span>
                        : n.signal > 0 && <span className="signal"><Signal rssi={n.signal / 2 - 100} /></span>}
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
          {waiting && (
            <div className="notice waiting" role="status">
              <Spinner size={16} />
              <div>
                <strong>{`The kit is trying to join ${waiting}`}</strong>
                <span>It keeps trying by itself for three minutes. If this is an iPhone hotspot, open Settings, then Personal Hotspot, and wait on that screen for about 20 seconds, then come back. An iPhone only lets a new device in while that screen is open.</span>
              </div>
            </div>
          )}
          {error && <p className="error" role="alert"><Alert /><span>{error}</span></p>}
          <div className="row-links">
            <button className="link" disabled={busy || looking} onClick={() => void look()}>{looking && networks !== null ? 'Looking…' : 'Look again'}</button>
            <button className="link" disabled={busy} onClick={() => { setAsking('other'); setPassword(''); setError(null) }}>Other network</button>
          </div>
        </>
      ) : (
        <form onSubmit={submit}>
          {asking === 'other' ? (
            <>
              <label>Network name
                <input value={ssid} onChange={(e) => setSsid(e.target.value)} autoCapitalize="off" autoCorrect="off" spellCheck={false} />
              </label>
              <label>Password
                <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
              </label>
            </>
          ) : (
            <label>{`Password for ${asking.ssid}`}
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoFocus />
            </label>
          )}
          {error && <p className="error" role="alert"><Alert /><span>{error}</span></p>}
          <button className="primary" type="submit" disabled={busy || !password || (asking === 'other' && !ssid)}>
            {joining ? <><Spinner />Joining…</> : 'Join'}
          </button>
          <button className="link" type="button" disabled={joining !== null} onClick={() => { setAsking(null); setError(null) }}>Back to the list</button>
        </form>
      )}
    </section>
  )
}
