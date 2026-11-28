import { describe, expect, it } from 'vitest'
import vectors from '../../../kit/tests/vectors.json'
import { CHUNK, Deframer, UUID, encodeCommand, frame, parseMotion } from './protocol'

const hex = (b: Uint8Array) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
const unhex = (h: string) => new Uint8Array((h.match(/../g) ?? []).map((x) => parseInt(x, 16)))
const utf8 = (s: string) => new TextEncoder().encode(s)

describe('framing matches the kit byte for byte', () => {
  it.each(vectors.frames)('frames %#', (v) => {
    expect(frame(utf8(v.payload_utf8)).map(hex)).toEqual(v.frames_hex)
  })
  it.each(vectors.frames)('deframes %#', (v) => {
    const d = new Deframer()
    const out = v.frames_hex.map((h) => d.feed(unhex(h)))
    expect(out.slice(0, -1).every((x) => x === null)).toBe(true)
    expect(new TextDecoder().decode(out[out.length - 1]!)).toBe(v.payload_utf8)
  })
  it('an empty message is one frame holding only the last-chunk marker', () => {
    expect(frame(new Uint8Array()).map(hex)).toEqual(['01'])
  })
  it('chunks are at most 180 bytes after the marker', () => {
    expect(CHUNK).toBe(180)
    expect(frame(new Uint8Array(400)).map((f) => f.length)).toEqual([181, 181, 41])
  })
  it('a deframer starts clean after each message and ignores empty values', () => {
    const d = new Deframer()
    expect(d.feed(new Uint8Array())).toBeNull()
    expect(new TextDecoder().decode(d.feed(unhex('016f6e65'))!)).toBe('one')
    expect(d.feed(unhex('007477'))).toBeNull()
    expect(new TextDecoder().decode(d.feed(unhex('016f'))!)).toBe('two')
  })
})

describe('commands and motion', () => {
  it('encodes a command as JSON with id and cmd first', () => {
    const raw = encodeCommand(7, 'wifi_join', { ssid: 'a', password: 'b' })
    expect(JSON.parse(new TextDecoder().decode(raw))).toEqual({ id: 7, cmd: 'wifi_join', ssid: 'a', password: 'b' })
  })
  it('parses the motion vector the kit packs', () => {
    const q = parseMotion(new DataView(unhex(vectors.motion.hex).buffer))
    expect(q).toEqual(vectors.motion.wxyz)
  })
  it('uses the kit service identifiers', () => {
    expect(UUID.service).toBe('d37e0001-5c4a-4b1e-9f6a-0d5e7e2a5992')
    expect([UUID.command, UUID.status, UUID.motion, UUID.reply].map((u) => u.slice(4, 8))).toEqual(['0002', '0003', '0004', '0005'])
  })
})
