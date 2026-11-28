import { useCallback, useEffect, useState } from 'react'
import { Logo } from '../components/Logo'
import { Alert, Bluetooth, Cube, Play, Spinner } from '../components/Icons'
import { MeshView } from '../components/MeshView'
import { Player } from '../components/Player'
import { Preview } from '../components/Preview'
import { clock, duration, message, size, when } from '../format'
import type { KitLink, KitStatus, Recording } from '../kit/KitLink'
import { WifiForm } from './WifiForm'

interface Props { kit: KitLink; name: string; status: KitStatus | null; linked: boolean; trouble?: string | null; onForget: () => void }

export function Kit({ kit, name, status, linked, trouble, onForget }: Props) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [recordings, setRecordings] = useState<Recording[]>([])
  const [playing, setPlaying] = useState<Recording | null>(null)
  const [viewing, setViewing] = useState<Recording | null>(null)             // whose 3D model is open
  const [refused, setRefused] = useState<{ name: string; text: string } | null>(null)   // a 3D build the kit would not start

  const refresh = useCallback(async () => {
    try { setRecordings(await kit.recordings()) } catch { /* shown again on the next refresh */ }
  }, [kit])
  useEffect(() => { if (linked) void refresh() }, [linked, refresh])
  // The kit can end a recording by itself (the five-minute cap, a full disk, the camera failing): list it then too.
  const recordingNow = status?.rec?.name ?? null
  useEffect(() => { if (linked && !recordingNow) void refresh() }, [recordingNow, linked, refresh])
  // The Wi-Fi form shows by itself when the kit is on no network; it can also be asked for, to move to another.
  const [changeWifi, setChangeWifi] = useState(false)
  const onWifi = status?.wifi_ssid ?? null
  useEffect(() => { setChangeWifi(false) }, [onWifi])
  // When a 3D build ends, the list says which recordings now have a model.
  const building = status?.mesh?.name ?? null
  useEffect(() => { if (linked && !building) void refresh() }, [building, linked, refresh])

  async function makeModel(name: string) {
    setRefused(null)
    try { await kit.meshBuild(name) } catch (e) { setRefused({ name, text: message(e) }) }
  }

  async function run(action: () => Promise<void>, then?: () => Promise<void>) {
    setBusy(true); setError(null)
    try { await action(); await then?.() } catch (e) { setError(message(e)) } finally { setBusy(false) }
  }

  const header = (pill?: React.ReactNode) => (
    <header className="topbar">
      <h1 className="title"><Logo /><span className="kitname">{name}</span></h1>
      {pill}
    </header>
  )

  if (!status) {
    return (
      <main className="screen">
        {header()}
        <div className="connecting">
          {trouble
            ? <p className="error" role="alert"><Alert /><span>{trouble} Trying again…</span></p>
            : <p className="camera-state" role="status"><Spinner />Connecting…</p>}
        </div>
        <button className="link" onClick={onForget}>Use a different kit</button>
      </main>
    )
  }

  const rec = status.rec
  const blocked = !linked || busy
  const cameraLine = !status.camera
    ? (status.error
        ? <p className="error" role="status"><Alert /><span>{status.error}</span></p>
        : <p className="camera-state" role="status"><Spinner />Starting the camera…</p>)
    : status.error ? <p className="error" role="status"><Alert /><span>{status.error}</span></p> : null

  return (
    <main className={rec ? "screen kit recording" : "screen kit"}>
      {header(<span className={status.online ? 'pill ok' : 'pill'}>{status.online ? 'Online' : 'Offline'}</span>)}
      {!linked && <p className="banner" role="status"><Bluetooth /><span>Reconnecting. The kit keeps recording.</span></p>}

      {/* First on the screen: without Wi-Fi there is no preview (the kit can be online through a cable and still not be on Wi-Fi), and below the fold it goes unseen. */}
      {(!status.wifi_ssid || changeWifi) && <WifiForm kit={kit} disabled={!linked} onJoined={() => setChangeWifi(false)} />}

      <Preview kit={kit} ip={status.ip} port={status.preview_port} exposure={status.exposure ?? 'auto'} disabled={!linked || !status.camera} />
      {cameraLine}

      {recordings.length > 0 && (
        <section className="group" aria-labelledby="recs">
          <header><h2 id="recs">Recordings</h2><span className="muted num">{recordings.length}</span></header>
          <ul className="inset">
            {recordings.map((r) => {
              const job = status.mesh?.name === r.name ? status.mesh : null
              const failed = refused?.name === r.name ? refused.text : status.mesh_error?.name === r.name ? status.mesh_error.text : null
              return (
                <li key={r.name} className="rec-row">
                  <div className="rec-main">
                    <button className="play" aria-label={`Play ${r.name}`} onClick={() => setPlaying(r)}>
                      <span className="glyph"><Play size={16} /></span>
                      <span className="what">
                        <span>{duration(r.seconds)}</span>
                        <span className="muted">{size(r.mb)} · On kit · {when(r.name)}</span>
                      </span>
                    </button>
                    <button className="link danger" disabled={blocked} aria-label={`Delete ${r.name}`}
                      onClick={() => { if (window.confirm('Delete this recording from the kit?')) void run(() => kit.deleteRecording(r.name), refresh) }}>
                      Delete
                    </button>
                  </div>
                  <div className="rec-3d">
                    {job ? (
                      <>
                        <div className="building">
                          <span className="line"><strong className="num">{job.percent}%</strong> <span>{job.stage}</span></span>
                          <div className="progress" role="progressbar" aria-label="Building the 3D model" aria-valuemin={0} aria-valuemax={100} aria-valuenow={job.percent}><i style={{ width: `${job.percent}%` }} /></div>
                        </div>
                        <button className="link" disabled={!linked} onClick={() => void kit.meshCancel().catch(() => {})}>Cancel</button>
                      </>
                    ) : r.mesh ? (
                      <button className="chip" aria-label={`View 3D model of ${r.name}`} onClick={() => setViewing(r)}><Cube size={16} />View 3D model</button>
                    ) : (
                      <button className="chip" disabled={!linked || !!status.mesh || !!rec} aria-label={`Make 3D model of ${r.name}`} onClick={() => void makeModel(r.name)}><Cube size={16} />Make 3D model</button>
                    )}
                  </div>
                  {failed && !job && <p className="error" role="alert"><Alert /><span>{failed}</span></p>}
                </li>
              )
            })}
          </ul>
        </section>
      )}
      {status.wifi_ssid && !changeWifi && (
        <button className="link" aria-label={`Kit Wi-Fi: ${status.wifi_ssid}. Change`} onClick={() => { setChangeWifi(true); window.scrollTo?.(0, 0) }}>
          Kit Wi-Fi: {status.wifi_ssid} · Change
        </button>
      )}
      <button className="link" onClick={onForget}>Use a different kit</button>

      {/* The one loud control lives in a dock at the bottom, under the thumb, and never scrolls away. */}
      <section className="dock" aria-label="Recording">
        <div className="dock-inner">
          {error && <p className="error" role="alert"><Alert /><span>{error}</span></p>}
          <div className="readout-line">
            {rec ? (
              <>
                <p className="timer"><span className="dot" aria-hidden="true" /><span className="clock">{clock(rec.seconds)}</span> <span className="muted">{size(rec.mb)}</span></p>
                {rec.seconds >= 270 && <p className="warn-chip">Stops at 5:00</p>}
              </>
            ) : (
              <p className="idle-line">{status.camera ? <><span className="num">{size(status.disk_free_mb)}</span> free on the kit · up to 5 min</> : 'Waiting for the camera'}</p>
            )}
          </div>
          {rec ? (
            <button className="stop" disabled={blocked} onClick={() => run(() => kit.recordStop(), refresh)}><span className="shutter-label">Stop</span></button>
          ) : (
            <button className="rec" disabled={blocked || !status.camera} onClick={() => run(() => kit.recordStart())}><span className="shutter-label">Record</span></button>
          )}
        </div>
      </section>

      {viewing && <MeshView rec={viewing} ip={status.ip} port={status.preview_port} onClose={() => setViewing(null)} />}
      {playing && <Player rec={playing} ip={status.ip} port={status.preview_port} onClose={() => setPlaying(null)} />}
    </main>
  )
}
