import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BleKit, type BleAdapter } from './BleKit'
import { KitError, type KitStatus } from './KitLink'
import { Deframer, UUID, frame } from './protocol'

const enc = (o: unknown) => new TextEncoder().encode(JSON.stringify(o))
const view = (b: Uint8Array) => new DataView(b.buffer, b.byteOffset, b.byteLength)
const STATUS: KitStatus = { state: 'idle', camera: true, disk_free_mb: 1, wifi_ssid: null, ip: null, online: false, rec: null, error: null, version: '0.1.0', preview_port: 8770, exposure: 'auto' }

/** A pretend Bluetooth plugin that records writes and lets the test play the kit. */
class FakeBle implements BleAdapter {
  notify = new Map<string, (v: DataView) => void>()
  writes: Uint8Array[] = []
  commands: { id: number; cmd: string; [k: string]: unknown }[] = []
  readFailures = 0
  connects = 0
  connectFails = false
  onDisconnect: (() => void) | null = null
  private de = new Deframer()
  initialize = vi.fn(async () => {})
  requestLEScan = vi.fn(async () => {})
  stopLEScan = vi.fn(async () => {})
  disconnect = vi.fn(async () => {})
  known = new Set<string>()
  held: { deviceId: string; name?: string }[] = []
  getConnectedDevices = vi.fn(async (_services: string[]) => this.held)
  connectGate: Promise<void> | null = null
  getDevices = vi.fn(async (ids: string[]) => { ids.forEach((i) => this.known.add(i)); return { devices: [] } })
  async connect(id: string, onDisconnect: () => void) {
    this.connects++
    // The real plugin forgets every device when the app restarts and refuses ids it has not been shown again.
    if (!this.known.has(id)) throw new Error("Device not found. Call 'requestDevice', 'requestLEScan' or 'getDevices' first.")
    if (this.connectFails) throw new Error('nope')
    if (this.connectGate) await this.connectGate
    this.onDisconnect = onDisconnect
  }
  async read(_id: string, _s: string, _c: string) {
    if (this.readFailures-- > 0) throw new Error('Encryption is insufficient.')
    return view(enc(STATUS))
  }
  async startNotifications(_id: string, _s: string, c: string, cb: (v: DataView) => void) { this.notify.set(c, cb) }
  async writeWithoutResponse(_id: string, _s: string, c: string, v: DataView) {
    expect(c).toBe(UUID.command)
    const bytes = new Uint8Array(v.buffer.slice(v.byteOffset, v.byteOffset + v.byteLength))
    this.writes.push(bytes)
    const whole = this.de.feed(bytes)
    if (whole) this.commands.push(JSON.parse(new TextDecoder().decode(whole)))
  }
  send(char: string, obj: unknown) { for (const f of frame(enc(obj))) this.notify.get(char)!(view(f)) }
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })
const settle = async () => { for (let i = 0; i < 10; i++) await Promise.resolve() }

async function connected() {
  const ble = new FakeBle()
  const kit = new BleKit(ble)
  await kit.connect('dev-1')
  return { ble, kit }
}

describe('BleKit', () => {
  it('connects to a remembered kit after an app restart, when the plugin no longer knows it', async () => {
    const ble = new FakeBle()
    const kit = new BleKit(ble)
    const link = vi.fn()
    kit.onLinkChange(link)
    await kit.connect('remembered-id')
    expect(ble.getDevices).toHaveBeenCalledWith(['remembered-id'])
    expect(link).toHaveBeenLastCalledWith(true)
  })

  it('connect reads status first, subscribes, and reports the link and the status', async () => {
    const ble = new FakeBle()
    const kit = new BleKit(ble)
    const status = vi.fn(), link = vi.fn()
    kit.onStatus(status); kit.onLinkChange(link)
    await kit.connect('dev-1')
    expect(status).toHaveBeenCalledWith(STATUS)
    expect(link).toHaveBeenLastCalledWith(true)
    expect([...ble.notify.keys()].sort()).toEqual([UUID.motion, UUID.reply, UUID.status].sort())
  })

  it('keeps retrying the first read while the phone is pairing', async () => {
    const ble = new FakeBle()
    ble.readFailures = 3
    const kit = new BleKit(ble)
    const done = kit.connect('dev-1')
    await vi.advanceTimersByTimeAsync(10_000)
    await done
    expect(ble.readFailures).toBeLessThan(0)
  })

  it('test_reply_matched_by_id_out_of_order', async () => {
    const { ble, kit } = await connected()
    const list = kit.recordings()
    const start = kit.recordStart()
    await settle()
    const [a, b] = ble.commands
    expect([a.cmd, b.cmd]).toEqual(['recordings', 'record_start'])
    ble.send(UUID.reply, { id: b.id, ok: true })
    ble.send(UUID.reply, { id: a.id, ok: true, recordings: [{ name: 'rec_20261128_120000', seconds: 5, mb: 9 }] })
    await expect(start).resolves.toBeUndefined()
    await expect(list).resolves.toEqual([{ name: 'rec_20261128_120000', seconds: 5, mb: 9 }])
  })

  it('a refusal rejects with the kit\'s words', async () => {
    const { ble, kit } = await connected()
    const p = kit.recordStop()
    await settle()
    ble.send(UUID.reply, { id: ble.commands[0].id, ok: false, error: 'not recording' })
    await expect(p).rejects.toThrow(new KitError('not recording'))
  })

  it('test_timeout_rejects_after_35s', async () => {
    const { kit } = await connected()
    const p = kit.recordStart()
    const outcome = p.then(() => 'ok', (e: Error) => e.message)
    await vi.advanceTimersByTimeAsync(34_000)
    expect(await Promise.race([outcome, Promise.resolve('pending')])).toBe('pending')
    await vi.advanceTimersByTimeAsync(1_500)
    expect(await outcome).toBe('The kit did not answer')
  })

  it('test_chunked_status_reassembled', async () => {
    const { ble, kit } = await connected()
    const seen = vi.fn()
    kit.onStatus(seen)
    const long: KitStatus = { ...STATUS, error: 'x'.repeat(400) }
    ble.send(UUID.status, long)
    expect(seen).toHaveBeenCalledTimes(1)
    expect(seen).toHaveBeenCalledWith(long)
  })

  it('a long command is split into values of at most 181 bytes', async () => {
    const { ble, kit } = await connected()
    void kit.wifiJoin('n'.repeat(32), 'p'.repeat(300)).catch(() => {})
    await settle()
    expect(ble.writes.length).toBeGreaterThan(1)
    expect(Math.max(...ble.writes.map((w) => w.length))).toBeLessThanOrEqual(181)
    expect(ble.commands[0]).toMatchObject({ cmd: 'wifi_join', ssid: 'n'.repeat(32), password: 'p'.repeat(300) })
  })

  it('wifiNetworks asks the kit to look and returns its list', async () => {
    const { ble, kit } = await connected()
    const p = kit.wifiNetworks()
    await settle()
    expect(ble.commands[0]).toMatchObject({ cmd: 'wifi_scan' })
    const networks = [{ ssid: 'Studio', signal: 61, kind: 'password', known: true }]
    ble.send(UUID.reply, { id: ble.commands[0].id, ok: true, networks })
    await expect(p).resolves.toEqual(networks)
  })

  it('wifiJoin reports whether the kit is on the network yet', async () => {
    const { ble, kit } = await connected()
    const p = kit.wifiJoin('Studio')
    await settle()
    ble.send(UUID.reply, { id: ble.commands[0].id, ok: true, joined: false })
    await expect(p).resolves.toBe(false)
  })

  it('wifiJoin without a password sends none', async () => {
    const { ble, kit } = await connected()
    void kit.wifiJoin('Studio').catch(() => {})
    await settle()
    expect(ble.commands[0]).toMatchObject({ cmd: 'wifi_join', ssid: 'Studio' })
    expect('password' in ble.commands[0]).toBe(false)
  })

  it('setExposure sends the exposure command with the chosen mode', async () => {
    const { ble, kit } = await connected()
    const p = kit.setExposure('2.5')
    await settle()
    expect(ble.commands[0]).toMatchObject({ cmd: 'exposure', mode: '2.5' })
    ble.send(UUID.reply, { id: ble.commands[0].id, ok: true })
    await expect(p).resolves.toBeUndefined()
  })

  it('motion values reach listeners', async () => {
    const { ble, kit } = await connected()
    const seen = vi.fn()
    kit.onMotion(seen)
    const v = new DataView(new ArrayBuffer(16)); v.setFloat32(0, 1, true)
    ble.notify.get(UUID.motion)!(v)
    expect(seen).toHaveBeenCalledWith([1, 0, 0, 0])
  })

  it('an unexpected disconnect fails pending commands, reports the link, and reconnects after 2 s', async () => {
    const { ble, kit } = await connected()
    const link = vi.fn()
    kit.onLinkChange(link)
    const p = kit.recordStart().then(() => 'ok', (e: Error) => e.message)
    await settle()
    ble.onDisconnect!()
    expect(link).toHaveBeenLastCalledWith(false)
    expect(await p).toBe('Lost the connection to the kit')
    await expect(kit.recordStop()).rejects.toThrow('Not connected to the kit')
    ble.connectFails = true
    await vi.advanceTimersByTimeAsync(2_100)
    expect(ble.connects).toBe(2)
    ble.connectFails = false
    await vi.advanceTimersByTimeAsync(2_100)
    expect(ble.connects).toBe(3)
    expect(link).toHaveBeenLastCalledWith(true)
  })

  it('disconnect() on purpose does not reconnect', async () => {
    const { ble, kit } = await connected()
    await kit.disconnect()
    ble.onDisconnect?.()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(ble.connects).toBe(1)
  })

  it('scan filters by the kit service, reports names, and the returned function stops it', async () => {
    const ble = new FakeBle()
    const kit = new BleKit(ble)
    const found = vi.fn()
    const stop = await kit.scan(found)
    const [opts, cb] = ble.requestLEScan.mock.calls[0] as unknown as [{ services: string[] }, (r: unknown) => void]
    expect(opts.services).toEqual([UUID.service])
    cb({ device: { deviceId: 'dev-1', name: 'determ-voxel-dev-5992e0' }, localName: 'Determ-5992e0', rssi: -68 })
    expect(found).toHaveBeenCalledWith({ id: 'dev-1', name: 'Determ-5992e0', rssi: -68 })
    stop()
    expect(ble.stopLEScan).toHaveBeenCalled()
  })

  it('scan also reports a kit this phone is already connected to, which no longer announces itself', async () => {
    const ble = new FakeBle()
    ble.held = [{ deviceId: 'dev-9', name: 'Determ-5992e0' }]
    const found = vi.fn()
    await new BleKit(ble).scan(found)
    expect(ble.getConnectedDevices).toHaveBeenCalledWith([UUID.service])
    expect(found).toHaveBeenCalledWith({ id: 'dev-9', name: 'Determ-5992e0', rssi: -50 })
  })

  it('a held kit that reports its computer name is shown under its kit name', async () => {
    const ble = new FakeBle()
    ble.held = [{ deviceId: 'dev-9', name: 'determ-voxel-dev-5992e0' }]
    const found = vi.fn()
    await new BleKit(ble).scan(found)
    expect(found).toHaveBeenCalledWith({ id: 'dev-9', name: 'Determ-5992e0', rssi: -50 })
  })

  it('forgetting the kit while a connection is still being made hangs up once it lands', async () => {
    const ble = new FakeBle()
    let land = () => {}
    ble.connectGate = new Promise<void>((r) => { land = r })
    const kit = new BleKit(ble)
    const link = vi.fn()
    kit.onLinkChange(link)
    const p = kit.connect('dev-1').catch(() => {})
    await settle()
    await kit.disconnect()
    ble.disconnect.mockClear()
    land()
    await p; await settle()
    expect(ble.disconnect).toHaveBeenCalledWith('dev-1')        // otherwise the phone holds the kit and nobody can find it
    expect(link).not.toHaveBeenCalledWith(true)
    expect(ble.notify.size).toBe(0)
  })

  it('a Bluetooth failure while scanning becomes a plain message', async () => {
    const ble = new FakeBle()
    ble.initialize.mockRejectedValueOnce(new Error('BLE permission denied'))
    await expect(new BleKit(ble).scan(() => {})).rejects.toThrow(KitError)
  })
})
