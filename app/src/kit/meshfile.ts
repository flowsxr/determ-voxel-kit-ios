import { KitError } from './KitLink'

/** A 3D model built on the kit: metres, y up, standing on y = 0 and centred over the origin. */
export interface Mesh {
  positions: Float32Array        // x y z per vertex
  colours: Uint8Array            // r g b and a spare byte per vertex
  indices: Uint32Array           // three vertex numbers per triangle
  size: [number, number, number] // how far it reaches along x, y and z
  uv?: Float32Array              // photo-textured models: where each vertex sits in the picture, 0..1 from its top-left
  picture?: Uint8Array           // ...and the picture itself, a JPEG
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

/** Reads the kit's photo-textured model: a .glb file holding one mesh and one JPEG picture. */
export function parseModel(buf: ArrayBuffer): Mesh {
  if (buf.byteLength < 28) throw damaged()
  const d = new DataView(buf)
  if (d.getUint32(0, true) !== 0x46546c67 || d.getUint32(4, true) !== 2 || d.getUint32(8, true) !== buf.byteLength) throw damaged()
  const textLength = d.getUint32(12, true)
  if (d.getUint32(16, true) !== 0x4e4f534a || 28 + textLength > buf.byteLength) throw damaged()
  const start = 28 + textLength
  if (d.getUint32(20 + textLength + 4, true) !== 0x004e4942 || start + d.getUint32(20 + textLength, true) > buf.byteLength) throw damaged()
  try {
    const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 20, textLength)))
    const part = doc.meshes[0].primitives[0]
    const cut = (accessor: number, per: number, bytes: number) => {
      const a = doc.accessors[accessor], v = doc.bufferViews[a.bufferView]
      const from = start + (v.byteOffset ?? 0) + (a.byteOffset ?? 0), length = a.count * per * bytes
      if (from + length > buf.byteLength) throw damaged()
      return { bytes: buf.slice(from, from + length), count: a.count as number, type: a.componentType as number }
    }
    const tri = cut(part.indices, 1, 4), pos = cut(part.attributes.POSITION, 3, 4), tex = cut(part.attributes.TEXCOORD_0, 2, 4)
    if (tri.type !== 5125 || pos.type !== 5126 || tex.type !== 5126 || pos.count !== tex.count || pos.count === 0 || tri.count === 0 || tri.count % 3) throw damaged()
    const positions = new Float32Array(pos.bytes), indices = new Uint32Array(tri.bytes), uv = new Float32Array(tex.bytes)
    for (let i = 0; i < indices.length; i++) if (indices[i] >= pos.count) throw damaged()
    const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity]
    for (let i = 0; i < positions.length; i++) {
      const v = positions[i], k = i % 3
      if (v < lo[k]) lo[k] = v
      if (v > hi[k]) hi[k] = v
    }
    if (!lo.every(Number.isFinite) || !hi.every(Number.isFinite)) throw damaged()
    const image = doc.bufferViews[doc.images[doc.textures[doc.materials[part.material].pbrMetallicRoughness.baseColorTexture.index].source].bufferView]
    const at = start + (image.byteOffset ?? 0)
    if (!(image.byteLength > 0) || at + image.byteLength > buf.byteLength) throw damaged()
    const picture = new Uint8Array(buf.slice(at, at + image.byteLength))
    return { positions, colours: new Uint8Array(0), indices, size: [hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]], uv, picture }
  } catch {
    throw damaged()
  }
}
