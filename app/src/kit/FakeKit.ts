import { KitError, Listeners, type Exposure, type FoundKit, type KitLink, type KitStatus, type Quaternion, type Recording, type WifiNetwork } from './KitLink'

const pad = (n: number, w = 2) => String(n).padStart(w, '0')

/** A kit that lives in memory and follows the real kit's rules. Used by tests and by the browser preview (?fake=1). */
export class FakeKit implements KitLink {
  static readonly ID = 'fake-1'
  private status = new Listeners<KitStatus>()
  private motion = new Listeners<Quaternion>()
  private link = new Listeners<boolean>()
  private linked = false
  private recs: Recording[] = []
  private clock = Date.now()
  private timer: ReturnType<typeof setInterval> | null = null
  private s: KitStatus = {
    state: 'idle', camera: true, disk_free_mb: 208000, wifi_ssid: 'Studio', ip: null, online: true, rec: null,
    error: null, version: '0.1.0', preview_port: 8770, exposure: 'auto',
  }

  /** Make time pass on its own (browser preview). Tests leave this off and drive the fake directly. */
  constructor(private live = false) {}

  async scan(onFound: (k: FoundKit) => void) {
    onFound({ id: FakeKit.ID, name: 'Determ-5992e0', rssi: -68 })
    return () => {}
  }

  async connect(_id: string) {
    this.linked = true
    this.link.emit(true)
    this.push()
    if (this.live && !this.timer) {
      let t = 0
      this.timer = setInterval(() => {
        t += 0.1
        this.motion.emit([Math.cos(Math.sin(t) * 0.3), Math.sin(Math.sin(t) * 0.3), 0, 0])
        if (this.s.rec && Math.round(t * 10) % 10 === 0) this.advance(1)
      }, 100)
    }
  }

  async disconnect() {
    this.linked = false
    if (this.timer) { clearInterval(this.timer); this.timer = null }
    this.link.emit(false)
  }

  onStatus(cb: (s: KitStatus) => void) { return this.status.add(cb) }
  onMotion(cb: (q: Quaternion) => void) { return this.motion.add(cb) }
  onLinkChange(cb: (connected: boolean) => void) { return this.link.add(cb) }

  networks: WifiNetwork[] = [
    { ssid: 'Studio', signal: 61, kind: 'password', known: true },
    { ssid: 'Neighbours', signal: 77, kind: 'password', known: false },
    { ssid: 'Cafe_Guest', signal: 70, kind: 'open', known: false },
    { ssid: 'Campus', signal: 70, kind: 'login', known: false },
  ]
  async wifiNetworks() { this.need(); return [...this.networks] }

  async wifiJoin(ssid: string, password?: string) {
    this.need()
    if (password === 'wrong') throw new KitError('wrong password')
    const net = this.networks.find((n) => n.ssid === ssid)
    if (password === undefined && net && !net.known && net.kind !== 'open') throw new KitError('this network needs a password')
    this.s = { ...this.s, online: true, wifi_ssid: ssid }
    this.push()
    return true
  }

  async recordStart() {
    this.need()
    if (this.s.rec) throw new KitError('already recording')
    if (!this.s.camera) throw new KitError(this.s.error ?? 'the camera is starting, try again in a few seconds')
    const d = new Date(this.clock)
    const name = `rec_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`
    this.clock += 1000
    this.s = { ...this.s, state: 'recording', rec: { name, seconds: 0, frames: 0, mb: 0 } }
    this.push()
  }

  async recordStop() {
    this.need()
    if (!this.s.rec) throw new KitError('not recording')
    const { name, seconds, mb } = this.s.rec
    this.recs = [{ name, seconds, mb }, ...this.recs]
    this.s = { ...this.s, state: 'idle', rec: null }
    this.push()
  }

  /** Tests: the kit ends the recording by itself (the five-minute cap, a full disk, the camera failing). */
  kitStops(error: string | null = null) {
    if (!this.s.rec) return
    const { name, seconds, mb } = this.s.rec
    this.recs = [{ name, seconds, mb }, ...this.recs]
    this.s = { ...this.s, state: error ? 'error' : 'idle', rec: null, error }
    this.push()
  }

  async recordings() { this.need(); return [...this.recs] }

  async meshBuild(name: string) {
    this.need()
    if (this.s.rec) throw new KitError('stop recording first')
    if (!this.recs.some((r) => r.name === name)) throw new KitError('no such recording')
    this.s = { ...this.s, mesh: { name, percent: 0, stage: 'Starting' }, mesh_error: null }
    this.push()
    if (this.live) this.pretendToBuild(name)
  }
  async meshCancel() { this.need(); this.s = { ...this.s, mesh: null }; this.push() }
  /** Tests: move a build along, finish it, or fail it. */
  meshProgress(percent: number, stage: string) { if (this.s.mesh) { this.s = { ...this.s, mesh: { ...this.s.mesh, percent, stage } }; this.push() } }
  meshDone(error?: string) {
    const name = this.s.mesh?.name
    if (!name) return
    if (!error) this.recs = this.recs.map((r) => (r.name === name ? { ...r, mesh: true } : r))
    this.s = { ...this.s, mesh: null, mesh_error: error ? { name, text: error } : null }
    this.push()
  }
  private pretendToBuild(name: string) {
    const stages = ['Following the camera', 'Tightening the path', 'Building the surface', 'Saving']
    let p = 0
    const t = setInterval(() => {
      if (this.s.mesh?.name !== name) { clearInterval(t); return }
      p += 7
      if (p >= 100) { clearInterval(t); this.meshDone() } else this.meshProgress(p, stages[Math.min(3, Math.floor(p / 30))])
    }, 400)
  }

  async deleteRecording(name: string) {
    this.need()
    if (!this.recs.some((r) => r.name === name)) throw new KitError('no such recording')
    this.recs = this.recs.filter((r) => r.name !== name)
  }

  async setExposure(mode: Exposure) {
    this.need()
    this.s = { ...this.s, exposure: mode }
    this.push()
  }

  // ---- test controls ----
  /** Let a recording run for some seconds. */
  advance(seconds: number) {
    if (!this.s.rec) return
    const sec = this.s.rec.seconds + seconds
    this.s = { ...this.s, rec: { ...this.s.rec, seconds: sec, frames: sec * 30, mb: sec * 18 } }
    if (this.linked) this.push()
  }
  setOnline(online: boolean) { this.s = { ...this.s, online, wifi_ssid: online ? this.s.wifi_ssid : null }; if (this.linked) this.push() }
  setCamera(camera: boolean, error: string | null = null) {
    this.s = { ...this.s, camera, error, state: this.s.rec ? 'recording' : error ? 'error' : 'idle' }
    if (this.linked) this.push()
  }
  setWifi(wifi_ssid: string | null) { this.s = { ...this.s, wifi_ssid }; if (this.linked) this.push() }
  setIp(ip: string | null) { this.s = { ...this.s, ip }; if (this.linked) this.push() }
  emitMotion(q: Quaternion) { this.motion.emit(q) }
  dropLink() { this.linked = false; this.link.emit(false) }
  restoreLink() { this.linked = true; this.link.emit(true); this.push() }

  private need() { if (!this.linked) throw new KitError('Not connected to the kit') }
  private push() { this.status.emit(this.s) }
}
