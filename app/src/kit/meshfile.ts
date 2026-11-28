import { KitError } from './KitLink'

/** A 3D model built on the kit: metres, y up, standing on y = 0 and centred over the origin. */
export interface Mesh {
  positions: Float32Array        // x y z per vertex
  colours: Uint8Array            // r g b and a spare byte per vertex
  indices: Uint32Array           // three vertex numbers per triangle
  size: [number, number, number] // how far it reaches along x, y and z
}

const damaged = () => new KitError('The 3D model file is damaged')

/** Reads the kit's mesh file: "DMS1", vertex count, triangle count, then positions, colours and triangles. */
export function parseMesh(buf: ArrayBuffer): Mesh {
  if (buf.byteLength < 12) throw damaged()
  const d = new DataView(buf)
  if (d.getUint32(0, false) !== 0x444d5331) throw damaged()
  const nv = d.getUint32(4, true), nt = d.getUint32(8, true)
  if (nv === 0 || nt === 0 || buf.byteLength !== 12 + nv * 16 + nt * 12) throw damaged()
  const positions = new Float32Array(buf.slice(12, 12 + nv * 12))
  const colours = new Uint8Array(buf.slice(12 + nv * 12, 12 + nv * 16))
  const indices = new Uint32Array(buf.slice(12 + nv * 16))
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity]
  for (let i = 0; i < positions.length; i++) {
    const v = positions[i], k = i % 3
    if (v < lo[k]) lo[k] = v
    if (v > hi[k]) hi[k] = v
  }
  for (let i = 0; i < indices.length; i++) if (indices[i] >= nv) throw damaged()
  if (!lo.every(Number.isFinite) || !hi.every(Number.isFinite)) throw damaged()
  return { positions, colours, indices, size: [hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]] }
}
