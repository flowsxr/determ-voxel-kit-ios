// Turning the kit's depth picture into 3D points, and the numbers the shader needs to colour them.
// The kit sends depth reduced in size; the calibration is for the camera's full-size pictures.

export interface Lens { w: number; h: number; K: number[][]; dist_opencv_k1k2p1p2k3k4k5k6: number[] }
export interface Calibration { color: Lens; depth: Lens; depth_to_color: { R: number[][]; T_mm: number[] }; imu_to_depth?: number[][] }
export interface Pair { w: number; h: number; depth: Uint16Array; jpeg: Uint8Array }

/** /pair.bin: "DPC1", width, height (uint16), JPEG length (uint32), depth as uint16 millimetres, the JPEG. */
export function parsePair(buf: ArrayBuffer): Pair | null {
  if (buf.byteLength < 12) return null
  const v = new DataView(buf)
  if (v.getUint32(0, false) !== 0x44504331) return null
  const w = v.getUint16(4, true), h = v.getUint16(6, true), jpegLen = v.getUint32(8, true)
  if (buf.byteLength !== 12 + w * h * 2 + jpegLen) return null
  const depth = new Uint16Array(w * h)
  for (let i = 0; i < depth.length; i++) depth[i] = v.getUint16(12 + i * 2, true)
  return { w, h, depth, jpeg: new Uint8Array(buf, 12 + w * h * 2, jpegLen) }
}

/** Points in the depth camera's frame, metres: x right, y down, z away from the camera. */
export function cloudPoints(depth: Uint16Array, w: number, h: number, calib: Calibration, rangeM: number,
  out?: Float32Array): { positions: Float32Array; count: number } {
  const positions = out && out.length >= w * h * 3 ? out : new Float32Array(w * h * 3)
  const scale = calib.depth.w / w                                   // reduced pixel -> full-size pixel
  const fx = calib.depth.K[0][0], fy = calib.depth.K[1][1], cx = calib.depth.K[0][2], cy = calib.depth.K[1][2]
  const far = rangeM * 1000
  let n = 0
  for (let y = 0; y < h; y++) {
    const yn = (y * scale - cy) / fy
    for (let x = 0; x < w; x++) {
      const mm = depth[y * w + x]
      if (mm === 0 || mm > far) continue
      const z = mm / 1000
      positions[n * 3] = ((x * scale - cx) / fx) * z
      positions[n * 3 + 1] = yn * z
      positions[n * 3 + 2] = z
      n++
    }
  }
  return { positions, count: n }
}

/** What the shader needs to find each point's colour in the colour picture (any size: units are picture widths). */
export function colourProjection(calib: Calibration) {
  const { color: c, depth_to_color: d } = calib
  const [k1, k2, , , k3] = c.dist_opencv_k1k2p1p2k3k4k5k6
  return {
    f: [c.K[0][0] / c.w, c.K[1][1] / c.h],
    c: [c.K[0][2] / c.w, c.K[1][2] / c.h],
    r: d.R.flat(),                                                  // row-major 3x3
    t: d.T_mm.map((mm) => mm / 1000),
    k: [k1, k2, k3],
  }
}
