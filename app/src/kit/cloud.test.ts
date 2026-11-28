import { describe, expect, it } from 'vitest'
import { cloudPoints, colourProjection, parsePair, type Calibration } from './cloud'

const CALIB: Calibration = {
  color: { w: 3840, h: 2160, K: [[2238.8, 0, 1881.9], [0, 2238.0, 1080.8], [0, 0, 1]], dist_opencv_k1k2p1p2k3k4k5k6: [0.0759, -0.1074, 0, 0, 0.0448, 0, 0, 0] },
  depth: { w: 640, h: 576, K: [[504.9, 0, 330.8], [0, 504.9, 313.5], [0, 0, 1]], dist_opencv_k1k2p1p2k3k4k5k6: [0, 0, 0, 0, 0, 0, 0, 0] },
  depth_to_color: { R: [[1, 0, 0], [0, 1, 0], [0, 0, 1]], T_mm: [-33, 0, 2] },
}

function pair(w: number, h: number, depth: number[], jpeg: number[]) {
  const buf = new ArrayBuffer(12 + depth.length * 2 + jpeg.length)
  const v = new DataView(buf)
  ;[0x44, 0x50, 0x43, 0x31].forEach((b, i) => v.setUint8(i, b))
  v.setUint16(4, w, true); v.setUint16(6, h, true); v.setUint32(8, jpeg.length, true)
  depth.forEach((d, i) => v.setUint16(12 + i * 2, d, true))
  jpeg.forEach((b, i) => v.setUint8(12 + depth.length * 2 + i, b))
  return buf
}

describe('parsePair', () => {
  it('splits the kit\'s reply into depth and the colour picture', () => {
    const p = parsePair(pair(2, 1, [1000, 2000], [0xff, 0xd8, 7]))!
    expect([p.w, p.h]).toEqual([2, 1])
    expect(Array.from(p.depth)).toEqual([1000, 2000])
    expect(Array.from(p.jpeg)).toEqual([0xff, 0xd8, 7])
  })
  it('rejects anything that is not a whole reply', () => {
    expect(parsePair(new ArrayBuffer(3))).toBeNull()
    expect(parsePair(pair(2, 2, [1, 2], [9]))).toBeNull()                 // says 4 depth values, carries 2
    const bad = pair(1, 1, [5], [9]); new DataView(bad).setUint8(0, 0x58)
    expect(parsePair(bad)).toBeNull()
  })
})

describe('cloudPoints', () => {
  it('puts the centre pixel straight ahead at its measured distance, in metres', () => {
    // a 2x-reduced image: the lens centre (330.8, 313.5) lands on pixel (165.4, 156.75)
    const w = 320, h = 288
    const depth = new Uint16Array(w * h)
    depth[157 * w + 165] = 2000
    const { positions, count } = cloudPoints(depth, w, h, CALIB, 7)
    expect(count).toBe(1)
    expect(Math.abs(positions[0])).toBeLessThan(0.01)
    expect(Math.abs(positions[1])).toBeLessThan(0.01)
    expect(positions[2]).toBeCloseTo(2.0, 5)
  })
  it('a pixel to the right of centre is to the right, by the lens geometry', () => {
    const w = 320, h = 288
    const depth = new Uint16Array(w * h)
    depth[157 * w + 265] = 1000                                           // 100 reduced pixels = 200 full pixels right
    const { positions } = cloudPoints(depth, w, h, CALIB, 7)
    expect(positions[0]).toBeCloseTo((2 * 265 + 0.5 * 0 - 330.8) / 504.9, 1)
  })
  it('skips pixels with no reading and pixels beyond the chosen range', () => {
    const depth = new Uint16Array([0, 500, 3000, 6500])
    expect(cloudPoints(depth, 4, 1, CALIB, 4).count).toBe(2)
    expect(cloudPoints(depth, 4, 1, CALIB, 7).count).toBe(3)
  })
})

describe('colourProjection', () => {
  it('gives the shader the colour lens in units of the picture, and the offset in metres', () => {
    const c = colourProjection(CALIB)
    expect(c.f[0]).toBeCloseTo(2238.8 / 3840, 6)
    expect(c.f[1]).toBeCloseTo(2238.0 / 2160, 6)
    expect(c.c[0]).toBeCloseTo(1881.9 / 3840, 6)
    expect(c.t).toEqual([-0.033, 0, 0.002])
    expect(c.r).toHaveLength(9)
    expect(c.k).toEqual([0.0759, -0.1074, 0.0448])
  })
})
