import { describe, expect, it } from 'vitest'
import { parseMesh, parseModel } from './meshfile'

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

/** A .glb as the kit writes it: triangles, positions, texture coordinates and a picture, each padded to four bytes. */
function glb(vertices: number[][], uv: number[][], triangles: number[][], picture: number[]) {
  const pad = (n: number) => (4 - (n % 4)) % 4
  const parts = [new Uint8Array(new Uint32Array(triangles.flat()).buffer), new Uint8Array(new Float32Array(vertices.flat()).buffer),
    new Uint8Array(new Float32Array(uv.flat()).buffer), new Uint8Array(picture)]
  const views: { buffer: number; byteOffset: number; byteLength: number }[] = []
  let offset = 0
  for (const p of parts) { views.push({ buffer: 0, byteOffset: offset, byteLength: p.length }); offset += p.length + pad(p.length) }
  const doc = {
    asset: { version: '2.0' }, meshes: [{ primitives: [{ attributes: { POSITION: 1, TEXCOORD_0: 2 }, indices: 0, material: 0 }] }],
    materials: [{ pbrMetallicRoughness: { baseColorTexture: { index: 0 } } }], textures: [{ source: 0 }], images: [{ bufferView: 3, mimeType: 'image/jpeg' }],
    accessors: [{ bufferView: 0, componentType: 5125, count: triangles.length * 3, type: 'SCALAR' }, { bufferView: 1, componentType: 5126, count: vertices.length, type: 'VEC3' },
      { bufferView: 2, componentType: 5126, count: uv.length, type: 'VEC2' }],
    bufferViews: views, buffers: [{ byteLength: offset }],
  }
  let text = JSON.stringify(doc)
  text += ' '.repeat(pad(text.length))
  const out = new ArrayBuffer(28 + text.length + offset), d = new DataView(out), bytes = new Uint8Array(out)
  d.setUint32(0, 0x46546c67, true); d.setUint32(4, 2, true); d.setUint32(8, out.byteLength, true)
  d.setUint32(12, text.length, true); d.setUint32(16, 0x4e4f534a, true)
  bytes.set(new TextEncoder().encode(text), 20)
  d.setUint32(20 + text.length, offset, true); d.setUint32(24 + text.length, 0x004e4942, true)
  parts.forEach((p, i) => bytes.set(p, 28 + text.length + views[i].byteOffset))
  return out
}
const UV = [[0, 1], [1, 1], [0, 0], [0.5, 0.5]], JPEG = [0xff, 0xd8, 0xff, 1, 2, 3, 0xff, 0xd9, 7]

describe('parseModel', () => {
  it('reads positions, texture coordinates, triangles and the picture', () => {
    const m = parseModel(glb(V, UV, T, JPEG))
    expect(Array.from(m.positions)).toEqual(V.flat())
    expect(Array.from(m.uv!)).toEqual(UV.flat())
    expect(Array.from(m.indices)).toEqual(T.flat())
    expect(Array.from(m.picture!)).toEqual(JPEG)
    expect(m.size).toEqual([1, 2, 3])
  })

  it('refuses a file that is not a model, is cut short, or points at vertices that are not there', () => {
    expect(() => parseModel(new ArrayBuffer(8))).toThrow('The 3D model file is damaged')
    expect(() => parseModel(file(V, C, T))).toThrow('The 3D model file is damaged')
    const whole = glb(V, UV, T, JPEG)
    expect(() => parseModel(whole.slice(0, whole.byteLength - 8))).toThrow('The 3D model file is damaged')
    expect(() => parseModel(glb(V, UV, [[0, 1, 9]], JPEG))).toThrow('The 3D model file is damaged')
    expect(() => parseModel(glb(V, UV.slice(0, 3), T, JPEG))).toThrow('The 3D model file is damaged')
    expect(() => parseModel(glb(V, UV, T, []))).toThrow('The 3D model file is damaged')
  })
})
