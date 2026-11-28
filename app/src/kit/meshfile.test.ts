import { describe, expect, it } from 'vitest'
import { parseMesh } from './meshfile'

/** The layout the kit writes: "DMS1", counts, x y z float32 per vertex, r g b + spare byte per vertex, uint32 triangles. */
function file(vertices: number[][], colours: number[][], triangles: number[][]) {
  const nv = vertices.length, nt = triangles.length
  const b = new ArrayBuffer(12 + nv * 16 + nt * 12), d = new DataView(b)
  ;[0x44, 0x4d, 0x53, 0x31].forEach((c, i) => d.setUint8(i, c))
  d.setUint32(4, nv, true); d.setUint32(8, nt, true)
  vertices.forEach((v, i) => v.forEach((x, k) => d.setFloat32(12 + i * 12 + k * 4, x, true)))
  colours.forEach((c, i) => c.forEach((x, k) => d.setUint8(12 + nv * 12 + i * 4 + k, x)))
  triangles.forEach((t, i) => t.forEach((x, k) => d.setUint32(12 + nv * 16 + i * 12 + k * 4, x, true)))
  return b
}
const V = [[0, 0, 0], [1, 0, 0], [0, 2, 0], [0, 0, 3]], C = [[255, 0, 0], [0, 255, 0], [0, 0, 255], [9, 9, 9]], T = [[0, 1, 2], [0, 2, 3]]

describe('parseMesh', () => {
  it('reads positions, colours and triangles', () => {
    const m = parseMesh(file(V, C, T))
    expect(Array.from(m.positions)).toEqual(V.flat())
    expect(Array.from(m.colours)).toEqual([255, 0, 0, 0, 0, 255, 0, 0, 0, 0, 255, 0, 9, 9, 9, 0])
    expect(Array.from(m.indices)).toEqual(T.flat())
    expect(m.size).toEqual([1, 2, 3])
  })

  it('refuses a file that is not a mesh, is cut short, or points at vertices that are not there', () => {
    expect(() => parseMesh(new ArrayBuffer(4))).toThrow('The 3D model file is damaged')
    const wrong = file(V, C, T); new DataView(wrong).setUint8(0, 0x58)
    expect(() => parseMesh(wrong)).toThrow('The 3D model file is damaged')
    expect(() => parseMesh(file(V, C, T).slice(0, 60))).toThrow('The 3D model file is damaged')
    expect(() => parseMesh(file(V, C, [[0, 1, 9]]))).toThrow('The 3D model file is damaged')
  })

  it('an empty model is refused', () => {
    expect(() => parseMesh(file([], [], []))).toThrow('The 3D model file is damaged')
  })
})
