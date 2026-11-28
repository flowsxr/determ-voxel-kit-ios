import { KitError, Listeners, type Exposure, type FoundKit, type KitLink, type KitStatus, type Quaternion, type Recording, type WifiNetwork } from './KitLink'
import { Deframer, UUID, encodeCommand, frame, parseMotion } from './protocol'

/** The part of @capacitor-community/bluetooth-le this app uses. Tests pass in a pretend one. */
export interface BleAdapter {
  initialize(): Promise<void>
  requestLEScan(options: { services: string[] }, callback: (result: ScanResult) => void): Promise<void>
  stopLEScan(): Promise<void>
  /** Re-introduces remembered devices to the plugin; it forgets them whenever the app restarts. */
  getDevices(deviceIds: string[]): Promise<unknown>
  /** Devices with this service that the phone already holds a connection to (they have stopped announcing themselves). */
  getConnectedDevices(services: string[]): Promise<{ deviceId: string; name?: string }[]>
  connect(deviceId: string, onDisconnect?: (deviceId: string) => void): Promise<void>
  disconnect(deviceId: string): Promise<void>
  read(deviceId: string, service: string, characteristic: string): Promise<DataView>
  startNotifications(deviceId: string, service: string, characteristic: string, callback: (value: DataView) => void): Promise<void>
  writeWithoutResponse(deviceId: string, service: string, characteristic: string, value: DataView): Promise<void>
}
interface ScanResult { device: { deviceId: string; name?: string }; localName?: string; rssi?: number }

const REPLY_TIMEOUT_MS = 35_000      // a Wi-Fi join can take 25 s on the kit
const RECONNECT_MS = 2_000
const PAIRING_TRIES = 15             // first read is refused until the person accepts the pairing prompt
const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))
const bytes = (v: DataView) => new Uint8Array(v.buffer, v.byteOffset, v.byteLength)
const view = (b: Uint8Array) => new DataView(b.buffer, b.byteOffset, b.byteLength)

interface Pending { resolve: (r: Record<string, unknown>) => void; reject: (e: Error) => void; timer: ReturnType<typeof setTimeout> }

/** The real kit, over Bluetooth LE. Wire format and its oddities: kit/spike/RESULT.md. */
export class BleKit implements KitLink {
  private status = new Listeners<KitStatus>()
  private motion = new Listeners<Quaternion>()
  private link = new Listeners<boolean>()
  private ble: Promise<BleAdapter>
  private deviceId: string | null = null     // the kit we want to stay connected to
  private linked = false
  private nextId = Math.floor(Math.random() * 1_000_000)
  private pending = new Map<number, Pending>()
  private ready = false

  constructor(ble?: BleAdapter) {
    this.ble = ble ? Promise.resolve(ble) : import('@capacitor-community/bluetooth-le').then((m) => m.BleClient as unknown as BleAdapter)
  }

  private async init(): Promise<BleAdapter> {
    const ble = await this.ble
    if (!this.ready) {
      try { await ble.initialize() } catch { throw new KitError('Bluetooth is not available. Turn it on and allow it for this app in Settings.') }
      this.ready = true
    }
    return ble
  }

  async scan(onFound: (k: FoundKit) => void): Promise<() => void> {
    const ble = await this.init()
    try {
      await ble.requestLEScan({ services: [UUID.service] }, (r) =>
        onFound({ id: r.device.deviceId, name: r.localName ?? r.device.name ?? 'Determ kit', rssi: r.rssi ?? -100 }))
    } catch { throw new KitError('Could not start looking for kits. Is Bluetooth on?') }
    // A kit the phone is still connected to does not announce itself, so looking alone would never find it.
    void ble.getConnectedDevices([UUID.service])
      .then((held) => held.forEach((d) => onFound({ id: d.deviceId, name: kitName(d.name), rssi: -50 })))
      .catch(() => {})
    return () => { void ble.stopLEScan().catch(() => {}) }
  }

  async connect(id: string): Promise<void> {
    this.deviceId = id
    try { await this.open(id) } catch (e) {
      this.retryLater(id)
      throw e instanceof KitError ? e : new KitError('Could not connect to the kit.')
    }
  }

  async disconnect(): Promise<void> {
    const id = this.deviceId
    this.deviceId = null
    this.down('Not connected to the kit')
    if (id) await (await this.ble).disconnect(id).catch(() => {})
  }

  onStatus(cb: (s: KitStatus) => void) { return this.status.add(cb) }
  onMotion(cb: (q: Quaternion) => void) { return this.motion.add(cb) }
  onLinkChange(cb: (connected: boolean) => void) { return this.link.add(cb) }

  async wifiNetworks(): Promise<WifiNetwork[]> {
    const r = await this.command('wifi_scan')
    return Array.isArray(r.networks) ? (r.networks as WifiNetwork[]) : []
  }
  async wifiJoin(ssid: string, password?: string) {
    const r = await this.command('wifi_join', password === undefined ? { ssid } : { ssid, password })
    return r.joined !== false
  }
  async recordStart() { await this.command('record_start') }
  async recordStop() { await this.command('record_stop') }
  async deleteRecording(name: string) { await this.command('delete', { name }) }
  async setExposure(mode: Exposure) { await this.command('exposure', { mode }) }
  async meshBuild(name: string) { await this.command('mesh_build', { name }) }
  async meshCancel() { await this.command('mesh_cancel') }
  async recordings(): Promise<Recording[]> {
    const r = await this.command('recordings')
    return Array.isArray(r.recordings) ? (r.recordings as Recording[]) : []
  }

  // ---- internals ----
  private async open(id: string) {
    const ble = await this.init()
    await ble.getDevices([id]).catch(() => {})
    await ble.connect(id, () => this.lost(id))
    // The person may have chosen "Use a different kit" while this was under way. Hang up, or the phone keeps
    // holding the kit, the kit stops announcing itself, and nothing can find it.
    const dropped = async () => { if (this.deviceId === id) return false; await ble.disconnect(id).catch(() => {}); return true }
    if (await dropped()) return
    let first: KitStatus | null = null
    for (let i = 0; i < PAIRING_TRIES && first === null; i++) {
      try { first = JSON.parse(new TextDecoder().decode(bytes(await ble.read(id, UUID.service, UUID.status)))) } catch { await sleep(2000) }
      if (await dropped()) return
    }
    if (first === null) {
      await ble.disconnect(id).catch(() => {})
      throw new KitError('Could not pair with the kit. Accept the pairing request and try again.')
    }
    const statusFrames = new Deframer(), replyFrames = new Deframer()
    await ble.startNotifications(id, UUID.service, UUID.status, (v) => {
      const m = statusFrames.feed(bytes(v))
      if (m) { try { this.status.emit(JSON.parse(new TextDecoder().decode(m))) } catch { /* a damaged message: the next one replaces it */ } }
    })
    await ble.startNotifications(id, UUID.service, UUID.reply, (v) => {
      const m = replyFrames.feed(bytes(v))
      if (m) { try { this.answered(JSON.parse(new TextDecoder().decode(m))) } catch { /* ignore */ } }
    })
    await ble.startNotifications(id, UUID.service, UUID.motion, (v) => { if (v.byteLength >= 16) this.motion.emit(parseMotion(v)) })
    if (await dropped()) return
    this.linked = true
    this.link.emit(true)
    this.status.emit(first)
  }

  private lost(id: string) {
    if (this.deviceId !== id) return        // we hung up on purpose
    this.down('Lost the connection to the kit')
    this.retryLater(id)
  }

  private retryLater(id: string) {
    setTimeout(() => {
      if (this.deviceId !== id || this.linked) return
      this.open(id).catch(() => this.retryLater(id))
    }, RECONNECT_MS)
  }

  private down(reason: string) {
    const was = this.linked
    this.linked = false
    for (const [, p] of this.pending) { clearTimeout(p.timer); p.reject(new KitError(reason)) }
    this.pending.clear()
    if (was) this.link.emit(false)
  }

  private answered(r: { id?: number; ok?: boolean; error?: string }) {
    const p = typeof r.id === 'number' ? this.pending.get(r.id) : undefined
    if (!p) return
    this.pending.delete(r.id!)
    clearTimeout(p.timer)
    if (r.ok) p.resolve(r as Record<string, unknown>)
    else p.reject(new KitError(r.error || 'The kit refused'))
  }

  private async command(cmd: string, args: Record<string, unknown> = {}): Promise<Record<string, unknown>> {
    const id = this.deviceId
    if (!id || !this.linked) throw new KitError('Not connected to the kit')
    const ble = await this.ble
    const n = ++this.nextId
    const reply = new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(n); reject(new KitError('The kit did not answer')) }, REPLY_TIMEOUT_MS)
      this.pending.set(n, { resolve, reject, timer })
    })
    try {
      for (const f of frame(encodeCommand(n, cmd, args))) await ble.writeWithoutResponse(id, UUID.service, UUID.command, view(f))
    } catch {
      const p = this.pending.get(n)
      if (p) { clearTimeout(p.timer); this.pending.delete(n); p.reject(new KitError('Could not send to the kit')) }
    }
    return reply
  }
}

/** A kit that is already connected reports its computer name ("determ-voxel-dev-5992e0"), not the name it announces. */
function kitName(name?: string): string {
  if (!name) return 'Determ kit'
  const tail = /([0-9a-f]{6})$/i.exec(name)
  return name.startsWith('Determ-') || !tail ? name : `Determ-${tail[1]}`
}
