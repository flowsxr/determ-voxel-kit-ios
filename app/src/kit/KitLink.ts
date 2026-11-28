// Everything the screens need from a kit. Two implementations: BleKit (the real one) and FakeKit (tests, browser).

export type KitState = 'idle' | 'recording' | 'error'

export interface KitStatus {
  state: KitState
  camera: boolean
  disk_free_mb: number
  wifi_ssid: string | null
  ip: string | null
  online: boolean
  rec: { name: string; seconds: number; frames: number; mb: number } | null
  error: string | null
  version: string
  preview_port: number
  exposure: Exposure
  /** A 3D model being built on the kit right now. */
  mesh?: MeshJob | null
  /** Why the last 3D model failed, in the kit's words. */
  mesh_error?: { name: string; text: string } | null
}

export interface MeshJob { name: string; percent: number; stage: string }

/** Shutter time in milliseconds, or automatic. Short times cut motion blur and add grain. */
export type Exposure = 'auto' | '10' | '5' | '2.5'

export interface Recording { name: string; seconds: number; mb: number; mesh?: boolean }      // mesh: a 3D model is ready
export interface FoundKit { id: string; name: string; rssi: number }
/** kind: open (no password), password, or login (needs a username: not supported). signal is 0 to 100, 0 when out of range. */
export interface WifiNetwork { ssid: string; signal: number; kind: 'open' | 'password' | 'login'; known: boolean }
export type Quaternion = [number, number, number, number]

/** A refusal or failure worded by the kit (or by the link), fit to show to the person as is. */
export class KitError extends Error {
  constructor(message: string) { super(message); this.name = 'KitError' }
}

export interface KitLink {
  /** Start looking for kits. Resolves to a function that stops the scan. */
  scan(onFound: (k: FoundKit) => void): Promise<() => void>
  connect(id: string): Promise<void>
  disconnect(): Promise<void>
  onStatus(cb: (s: KitStatus) => void): () => void
  onMotion(cb: (q: Quaternion) => void): () => void
  onLinkChange(cb: (connected: boolean) => void): () => void
  /** Networks the kit remembers or can see. */
  wifiNetworks(): Promise<WifiNetwork[]>
  /** With no password: a network the kit remembers, or an open one.
   *  False means the network is not letting the kit on yet and the kit keeps trying by itself for a few minutes. */
  wifiJoin(ssid: string, password?: string): Promise<boolean>
  recordStart(): Promise<void>
  recordStop(): Promise<void>
  recordings(): Promise<Recording[]>
  deleteRecording(name: string): Promise<void>
  setExposure(mode: Exposure): Promise<void>
  /** Build a 3D model of a recording, on the kit. Progress arrives in the status. Takes about as long as four times the recording. */
  meshBuild(name: string): Promise<void>
  meshCancel(): Promise<void>
}

export class Listeners<T> {
  private set = new Set<(v: T) => void>()
  add(cb: (v: T) => void): () => void { this.set.add(cb); return () => { this.set.delete(cb) } }
  emit(v: T) { for (const cb of [...this.set]) cb(v) }
}
