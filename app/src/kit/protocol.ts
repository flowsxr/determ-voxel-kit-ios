// Wire format shared with the kit (kit/agent/protocol.py). Test data: kit/tests/vectors.json.

export const UUID = {
  service: 'd37e0001-5c4a-4b1e-9f6a-0d5e7e2a5992',
  command: 'd37e0002-5c4a-4b1e-9f6a-0d5e7e2a5992', // write without response, framed
  status: 'd37e0003-5c4a-4b1e-9f6a-0d5e7e2a5992', // read: plain JSON (also triggers pairing). notify: framed JSON
  motion: 'd37e0004-5c4a-4b1e-9f6a-0d5e7e2a5992', // notify: four float32, w x y z
  reply: 'd37e0005-5c4a-4b1e-9f6a-0d5e7e2a5992', // notify: framed JSON
} as const

export const CHUNK = 180

/** Split a message into Bluetooth values: one marker byte (1 on the last chunk, else 0) then the data. */
export function frame(payload: Uint8Array, chunk = CHUNK): Uint8Array[] {
  const out: Uint8Array[] = []
  for (let i = 0; i < payload.length || out.length === 0; i += chunk) {
    const part = payload.subarray(i, i + chunk)
    const f = new Uint8Array(part.length + 1)
    f[0] = i + chunk >= payload.length ? 1 : 0
    f.set(part, 1)
    out.push(f)
  }
  return out
}

export class Deframer {
  private parts: Uint8Array[] = []

  /** Returns the whole message when its last chunk arrives, otherwise null. */
  feed(chunk: Uint8Array): Uint8Array | null {
    if (chunk.length === 0) return null
    this.parts.push(chunk.subarray(1))
    if (chunk[0] !== 1) return null
    const out = new Uint8Array(this.parts.reduce((n, p) => n + p.length, 0))
    let at = 0
    for (const p of this.parts) { out.set(p, at); at += p.length }
    this.parts = []
    return out
  }
}

export function encodeCommand(id: number, cmd: string, args: Record<string, unknown> = {}): Uint8Array {
  return new TextEncoder().encode(JSON.stringify({ id, cmd, ...args }))
}

export function parseMotion(v: DataView): [number, number, number, number] {
  return [v.getFloat32(0, true), v.getFloat32(4, true), v.getFloat32(8, true), v.getFloat32(12, true)]
}
