import { describe, expect, it } from 'vitest'
import { axesMesh, heading, kitMesh, pose, type Quaternion4 } from './shape'

const apply = (m: number[], v: number[]) => [0, 1, 2].map((r) => m[r * 3] * v[0] + m[r * 3 + 1] * v[1] + m[r * 3 + 2] * v[2])
const turned = (degrees: number): Quaternion4 => {          // the kit sitting level, turned about the vertical
  const a = (degrees * Math.PI) / 360
  return [Math.cos(a), 0, 0, Math.sin(a)]
}

describe('kitMesh', () => {
  const mesh = kitMesh()

  it('is whole triangles with a normal and a colour for every corner', () => {
    expect(mesh.positions.length).toBeGreaterThan(0)
    expect(mesh.positions.length % 9).toBe(0)
    expect(mesh.normals.length).toBe(mesh.positions.length)
    expect(mesh.colours.length).toBe(mesh.positions.length)
  })

  it('has unit normals', () => {
    for (let i = 0; i < mesh.normals.length; i += 3) {
      expect(Math.hypot(mesh.normals[i], mesh.normals[i + 1], mesh.normals[i + 2])).toBeCloseTo(1, 3)
    }
  })

  it('has the proportions of the kit: wider than deep, deeper than tall, lens sticking out in front', () => {
    const lo = [9, 9, 9], hi = [-9, -9, -9]
    for (let i = 0; i < mesh.positions.length; i++) {
      lo[i % 3] = Math.min(lo[i % 3], mesh.positions[i]); hi[i % 3] = Math.max(hi[i % 3], mesh.positions[i])
    }
    expect(hi[0] - lo[0]).toBeCloseTo(1.0, 1)
    expect(hi[1] - lo[1]).toBeCloseTo(0.72, 1)
    expect(lo[2]).toBeCloseTo(-0.45, 2)
    expect(hi[2]).toBeGreaterThan(0.48)
    expect(hi[2]).toBeLessThan(0.56)
  })

  it('has a dark window on the front and a light grey body', () => {
    let darkFront = 0, greyBack = 0
    for (let i = 0; i < mesh.positions.length; i += 3) {
      const light = (mesh.colours[i] + mesh.colours[i + 1] + mesh.colours[i + 2]) / 3
      if (mesh.positions[i + 2] > 0.45 && light < 0.12) darkFront++
      if (mesh.positions[i + 2] < 0 && light > 0.6) greyBack++
    }
    expect(darkFront).toBeGreaterThan(30)
    expect(greyBack).toBeGreaterThan(100)
  })
})

describe('pose', () => {
  it('with no motion data shows the front, the top and the right-hand side, the right way up', () => {
    const m = pose(null, 0)
    expect(apply(m, [0, 0, 1])[2]).toBeGreaterThan(0.6)      // front faces the viewer
    expect(apply(m, [0, 1, 0])[2]).toBeGreaterThan(0.1)      // top is visible
    expect(apply(m, [1, 0, 0])[2]).toBeGreaterThan(0.1)      // so is the side on the viewer's right
    expect(apply(m, [0, 1, 0])[1]).toBeGreaterThan(0.85)     // up is up
    expect(apply(m, [1, 0, 0])[0]).toBeGreaterThan(0.6)      // not mirrored
  })

  it('a level kit looks the same whichever way it first faced', () => {
    const rest = pose(null, 0)
    for (const d of [0, 70, 180, -120]) {
      const q = turned(d)
      pose(q, heading(q)).forEach((v, i) => expect(v).toBeCloseTo(rest[i], 5))
    }
  })

  it('turning the kit to its left turns the model to its left', () => {
    const start = turned(40), now = turned(70)               // 30 degrees anticlockwise seen from above
    const front = apply(pose(now, heading(start)), [0, 0, 1])
    expect(front[0]).toBeGreaterThan(apply(pose(start, heading(start)), [0, 0, 1])[0])
  })

  it('a kit lying on its side is drawn on its side', () => {
    const a = -Math.PI / 4
    const q: Quaternion4 = [Math.cos(a), Math.sin(a), 0, 0]  // the kit's right-hand side now points at the ceiling
    expect(apply(pose(q, heading(q)), [1, 0, 0])[1]).toBeGreaterThan(0.85)
  })

  it('is a pure rotation', () => {
    const q: Quaternion4 = [0.5, 0.5, -0.5, 0.5]
    const m = pose(q, 0.3)
    for (const v of [[1, 0, 0], [0, 1, 0], [0, 0, 1]]) expect(Math.hypot(...apply(m, v))).toBeCloseTo(1, 5)
  })
})

describe('axesMesh', () => {
  const mesh = axesMesh()
  it('is three coloured bars that reach out of the kit along x (red), y (green) and z (blue)', () => {
    expect(mesh.positions.length % 9).toBe(0)
    expect(mesh.normals.length).toBe(mesh.positions.length)
    const reach = [0, 0, 0]
    for (let i = 0; i < mesh.positions.length; i += 3) {
      const c = [mesh.colours[i], mesh.colours[i + 1], mesh.colours[i + 2]]
      const axis = c.indexOf(Math.max(...c))
      for (let k = 0; k < 3; k++) if (k !== axis) expect(Math.abs(mesh.positions[i + k])).toBeLessThan(0.03)   // each bar stays on its own axis
      reach[axis] = Math.max(reach[axis], mesh.positions[i + axis])
    }
    expect(reach[0]).toBeGreaterThan(0.75)       // past the side (0.5)
    expect(reach[1]).toBeGreaterThan(0.6)        // past the top (0.36)
    expect(reach[2]).toBeGreaterThan(0.75)       // past the lens (0.51)
  })
})
