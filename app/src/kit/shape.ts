/** The Determ Voxel kit as a small 3D model, and how to turn it to match the real kit's motion sensor.
 *
 *  Model axes, looking at the front of the kit: x to your right, y up, z towards you. Width is 1. */

export type Quaternion4 = [number, number, number, number]          // w x y z, sensor axes into a z-up world
export interface Mesh { positions: Float32Array; normals: Float32Array; colours: Float32Array }
type V3 = [number, number, number]

const HX = 0.5, HY = 0.36, HZ = 0.45, ROUND = 0.09                  // half sizes and edge rounding
const BODY: V3 = [0.72, 0.73, 0.75], TRIM: V3 = [0.5, 0.51, 0.53], COVER: V3 = [0.8, 0.81, 0.83]
const GLASS: V3 = [0.05, 0.05, 0.06], BARREL: V3 = [0.11, 0.11, 0.13], SLOT: V3 = [0.2, 0.2, 0.22]

const cross = (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
const unit = (a: V3): V3 => { const n = Math.hypot(...a) || 1; return [a[0] / n, a[1] / n, a[2] / n] }

class Builder {
  p: number[] = []; n: number[] = []; c: number[] = []
  tri(a: V3, b: V3, c: V3, na: V3, nb: V3, nc: V3, colour: V3) {
    this.p.push(...a, ...b, ...c); this.n.push(...na, ...nb, ...nc); this.c.push(...colour, ...colour, ...colour)
  }
}

/** A flat patch of the kit's surface: 2D shapes drawn on it sit just proud of the body. */
class Face {
  private normal: V3
  constructor(private b: Builder, private origin: V3, private u: V3, private v: V3) { this.normal = unit(cross(u, v)) }
  private at([x, y]: number[], lift: number): V3 {
    return [0, 1, 2].map((i) => this.origin[i] + this.u[i] * x + this.v[i] * y + this.normal[i] * lift) as V3
  }
  /** A filled convex outline. */
  fill(outline: number[][], colour: V3, lift = 0.004) {
    const cx = outline.reduce((s, q) => s + q[0], 0) / outline.length, cy = outline.reduce((s, q) => s + q[1], 0) / outline.length
    const mid = this.at([cx, cy], lift)
    outline.forEach((q, i) => {
      this.b.tri(mid, this.at(q, lift), this.at(outline[(i + 1) % outline.length], lift), this.normal, this.normal, this.normal, colour)
    })
  }
  /** A band between two circles, which may sit at different heights (a cone when they do). */
  band(cx: number, cy: number, r0: number, r1: number, colour: V3, lift0 = 0.004, lift1 = lift0) {
    const ring = (r: number) => circle(cx, cy, r)
    const a = ring(r0), b = ring(r1)
    a.forEach((_, i) => {
      const j = (i + 1) % a.length
      const [p0, p1, p2, p3] = [this.at(a[i], lift0), this.at(a[j], lift0), this.at(b[j], lift1), this.at(b[i], lift1)]
      const n = lift0 === lift1 ? this.normal : unit(cross([p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]], [p3[0] - p0[0], p3[1] - p0[1], p3[2] - p0[2]]))
      const out = n[0] * this.normal[0] + n[1] * this.normal[1] + n[2] * this.normal[2] < 0 ? ([-n[0], -n[1], -n[2]] as V3) : n
      this.b.tri(p0, p1, p2, out, out, out, colour); this.b.tri(p0, p2, p3, out, out, out, colour)
    })
  }
}

function circle(cx: number, cy: number, r: number, steps = 28): number[][] {
  return Array.from({ length: steps }, (_, i) => [cx + r * Math.cos((i * 2 * Math.PI) / steps), cy + r * Math.sin((i * 2 * Math.PI) / steps)])
}

function roundRect(cx: number, cy: number, w: number, h: number, r: number): number[][] {
  const out: number[][] = []
  const corners = [[1, 1, 0], [-1, 1, 90], [-1, -1, 180], [1, -1, 270]]
  for (const [sx, sy, start] of corners) {
    for (let i = 0; i <= 6; i++) {
      const a = ((start + i * 15) * Math.PI) / 180
      out.push([cx + sx * (w / 2 - r) + r * Math.cos(a), cy + sy * (h / 2 - r) + r * Math.sin(a)])
    }
  }
  return out
}

/** Grid lines across one side of the body: evenly spread on the flat part, by equal angle around each rounded edge. */
function lines(half: number): number[] {
  const flat = half - ROUND, out: number[] = []
  for (let k = 4; k >= 1; k--) out.push(-flat - ROUND * Math.tan((k * Math.PI) / 16))
  for (let i = 0; i <= 6; i++) out.push(-flat + (2 * flat * i) / 6)
  for (let k = 1; k <= 4; k++) out.push(flat + ROUND * Math.tan((k * Math.PI) / 16))
  return out
}

function body(b: Builder) {
  const half = [HX, HY, HZ]
  const rounded = (p: V3): [V3, V3] => {
    const inner = p.map((v, i) => Math.max(-(half[i] - ROUND), Math.min(half[i] - ROUND, v))) as V3
    const n = unit([p[0] - inner[0], p[1] - inner[1], p[2] - inner[2]])
    return [[inner[0] + ROUND * n[0], inner[1] + ROUND * n[1], inner[2] + ROUND * n[2]], n]
  }
  for (let axis = 0; axis < 3; axis++) {
    const i = (axis + 1) % 3, j = (axis + 2) % 3
    const us = lines(half[i]), vs = lines(half[j])
    for (const side of [-1, 1]) {
      const corner = (u: number, v: number) => { const p: V3 = [0, 0, 0]; p[axis] = side * half[axis]; p[i] = u; p[j] = v; return rounded(p) }
      for (let a = 0; a + 1 < us.length; a++) for (let c = 0; c + 1 < vs.length; c++) {
        const [p0, n0] = corner(us[a], vs[c]), [p1, n1] = corner(us[a + 1], vs[c])
        const [p2, n2] = corner(us[a + 1], vs[c + 1]), [p3, n3] = corner(us[a], vs[c + 1])
        b.tri(p0, p1, p2, n0, n1, n2, BODY); b.tri(p0, p2, p3, n0, n2, n3, BODY)
      }
    }
  }
}

let cached: Mesh | null = null

/** The kit: a rounded grey box with the dark camera window, lens, sensor ring, cover, cap, screws and vents. */
export function kitMesh(): Mesh {
  if (cached) return cached
  const b = new Builder()
  body(b)

  const front = new Face(b, [0, 0, HZ], [1, 0, 0], [0, 1, 0])
  front.fill(roundRect(-0.03, -0.14, 0.8, 0.34, 0.05), GLASS)
  front.fill(roundRect(0.33, -0.16, 0.13, 0.27, 0.04), COVER, 0.012)
  front.band(0.27, 0.17, 0.112, 0.119, TRIM)                           // the round cap, top right
  for (const x of [-0.43, 0.43]) for (const y of [-0.29, 0.29]) front.fill(circle(x, y, 0.014, 12), TRIM)
  front.band(0.05, -0.14, 0.066, 0.074, SLOT, 0.008)                   // the depth sensor's ring
  front.fill(circle(-0.22, -0.14, 0.13), [0.08, 0.08, 0.09], 0.008)   // the lens, from its surround inwards
  front.band(-0.22, -0.14, 0.112, 0.086, BARREL, 0.008, 0.06)
  front.fill(circle(-0.22, -0.14, 0.086), [0.07, 0.07, 0.08], 0.06)
  front.fill(circle(-0.22, -0.14, 0.046), [0.17, 0.19, 0.26], 0.062)
  front.fill(circle(-0.235, -0.125, 0.014, 12), [0.45, 0.5, 0.6], 0.064)

  const top = new Face(b, [0, HY, 0], [1, 0, 0], [0, 0, -1])
  for (let i = -2; i <= 2; i++) top.fill(roundRect(i * 0.042, -0.2, 0.02, 0.1, 0.01), SLOT)

  const side = new Face(b, [HX, 0, 0], [0, 0, -1], [0, 1, 0])
  for (const y of [0.13, -0.04]) for (let i = 0; i < 9; i++) side.fill(roundRect(-0.08 + i * 0.04, y, 0.014, 0.13, 0.007), SLOT)

  cached = { positions: new Float32Array(b.p), normals: new Float32Array(b.n), colours: new Float32Array(b.c) }
  return cached
}

let cachedAxes: Mesh | null = null

/** Three bars from the middle of the kit out along its x (red, its left), y (green, up) and z (blue, the lens) axes. */
export function axesMesh(): Mesh {
  if (cachedAxes) return cachedAxes
  const b = new Builder(), w = 0.014
  const bars: [number, V3][] = [[0.86, [0.95, 0.3, 0.27]], [0.72, [0.2, 0.8, 0.45]], [0.9, [0.3, 0.55, 1.0]]]
  bars.forEach(([length, colour], axis) => {
    const i = (axis + 1) % 3, j = (axis + 2) % 3
    const at = (along: number, u: number, v: number) => { const p: V3 = [0, 0, 0]; p[axis] = along; p[i] = u; p[j] = v; return p }
    const dir = (k: number, sign: number) => { const n: V3 = [0, 0, 0]; n[k] = sign; return n }
    for (const side of [-1, 1]) {
      const n1 = dir(i, side), n2 = dir(j, side)                      // the four long faces
      b.tri(at(0, side * w, -w), at(length, side * w, -w), at(length, side * w, w), n1, n1, n1, colour)
      b.tri(at(0, side * w, -w), at(length, side * w, w), at(0, side * w, w), n1, n1, n1, colour)
      b.tri(at(0, -w, side * w), at(length, -w, side * w), at(length, w, side * w), n2, n2, n2, colour)
      b.tri(at(0, -w, side * w), at(length, w, side * w), at(0, w, side * w), n2, n2, n2, colour)
    }
    const end = dir(axis, 1)
    b.tri(at(length, -w, -w), at(length, w, -w), at(length, w, w), end, end, end, colour)
    b.tri(at(length, -w, -w), at(length, w, w), at(length, -w, w), end, end, end, colour)
  })
  cachedAxes = { positions: new Float32Array(b.p), normals: new Float32Array(b.n), colours: new Float32Array(b.c) }
  return cachedAxes
}

// ---- turning the model to match the kit -------------------------------------------------------------------------------

type M3 = number[]                                                      // row-major 3x3
const mul = (a: M3, b: M3): M3 => {
  const o = new Array(9).fill(0)
  for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++) for (let k = 0; k < 3; k++) o[r * 3 + c] += a[r * 3 + k] * b[k * 3 + c]
  return o
}

function rotation([w, x, y, z]: Quaternion4): M3 {
  return [
    1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y),
    2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x),
    2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y),
  ]
}

// Model axes written in the motion sensor's axes. The sensor has x out of the back of the kit and z out of the top
// (the camera is mounted upside down in the kit; its own calibration gives the sensor-to-camera turn used here).
const MODEL_TO_SENSOR: M3 = [0, 0, -1, -1, 0, 0, 0, 1, 0]
// World (kit facing +x, z up) to the screen (x right, y up, z towards the viewer), then the three-quarter view.
const FACING: M3 = [0, 1, 0, 0, 0, 1, 1, 0, 0]
const YAW = (-32 * Math.PI) / 180, PITCH = (20 * Math.PI) / 180
const VIEW: M3 = mul(
  [1, 0, 0, 0, Math.cos(PITCH), -Math.sin(PITCH), 0, Math.sin(PITCH), Math.cos(PITCH)],
  mul([Math.cos(YAW), 0, Math.sin(YAW), 0, 1, 0, -Math.sin(YAW), 0, Math.cos(YAW)], FACING))

/** Which way the kit faces, as an angle about the vertical. Nothing fixes this (no compass), so the view starts from it. */
export function heading(q: Quaternion4): number {
  const r = rotation(q)
  return Math.atan2(-r[3], -r[0])                                       // the kit looks along the sensor's -x
}

/** Model-to-screen rotation (row-major 3x3) for the kit's orientation, seen from where it faced at `start`. */
export function pose(q: Quaternion4 | null, start: number): number[] {
  const quat: Quaternion4 = q ?? [1, 0, 0, 0]
  const from = q ? start : heading(quat)
  const unturn: M3 = [Math.cos(from), Math.sin(from), 0, -Math.sin(from), Math.cos(from), 0, 0, 0, 1]
  return mul(VIEW, mul(unturn, mul(rotation(quat), MODEL_TO_SENSOR)))
}
