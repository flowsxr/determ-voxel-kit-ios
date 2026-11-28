import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { KitLink } from '../kit/KitLink'
import { axesMesh, heading, kitMesh, pose, type Mesh, type Quaternion4 } from '../kit/shape'

const VERT = `
attribute vec3 a_pos; attribute vec3 a_normal; attribute vec3 a_colour;
uniform mat3 u_pose; uniform vec2 u_scale;
varying vec3 v_colour;
void main() {
  vec3 p = u_pose * a_pos;
  float lit = max(dot(normalize(u_pose * a_normal), normalize(vec3(-0.3, 0.55, 0.78))), 0.0);
  v_colour = a_colour * (0.56 + 0.52 * lit);
  float w = 1.0 - p.z * 0.22;                           // a little perspective: nearer parts draw larger
  gl_Position = vec4(p.xy * u_scale, 5.0 * w - 4.8, w); // depth runs -1 (near, w 0.8) to 1 (far, w 1.2)
}`
const FRAG = `
precision mediump float;
varying vec3 v_colour;
void main() { gl_FragColor = vec4(v_colour, 1.0); }`

/** Blend two orientations part of the way, taking the short way round. */
function towards(a: Quaternion4, b: Quaternion4, t: number): Quaternion4 {
  const sign = a[0] * b[0] + a[1] * b[1] + a[2] * b[2] + a[3] * b[3] < 0 ? -1 : 1
  const q = a.map((v, i) => v + (sign * b[i] - v) * t)
  const n = Math.hypot(...q) || 1
  return q.map((v) => v / n) as Quaternion4
}

interface Props {
  kit?: KitLink             // given a connected kit, the model turns as the real one turns
  axes?: boolean            // draw the kit's x, y and z axes through it
  leanOnly?: boolean        // show tilt but keep the lens facing the viewer, whichever way the kit is turned
  fallback?: ReactNode      // shown instead where 3D drawing is unavailable
  className?: string
}

/** The kit drawn in 3D. */
export function KitModel({ kit, axes = false, leanOnly = false, fallback = null, className = 'kit-model' }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [missing, setMissing] = useState(false)

  useEffect(() => {
    const el = canvas.current!
    const gl = el.getContext('webgl', { antialias: true, alpha: true })
    if (!gl) { setMissing(true); return }
    const shader = (type: number, src: string) => { const s = gl.createShader(type)!; gl.shaderSource(s, src); gl.compileShader(s); return s }
    const program = gl.createProgram()!
    gl.attachShader(program, shader(gl.VERTEX_SHADER, VERT)); gl.attachShader(program, shader(gl.FRAGMENT_SHADER, FRAG))
    gl.linkProgram(program); gl.useProgram(program)
    const join = (a: Float32Array, b: Float32Array) => { const o = new Float32Array(a.length + b.length); o.set(a); o.set(b, a.length); return o }
    const body = kitMesh(), bars = axesMesh()
    const mesh: Mesh = !axes ? body : { positions: join(body.positions, bars.positions), normals: join(body.normals, bars.normals), colours: join(body.colours, bars.colours) }
    const feed = (name: string, data: Float32Array) => {
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW)
      const at = gl.getAttribLocation(program, name); gl.enableVertexAttribArray(at); gl.vertexAttribPointer(at, 3, gl.FLOAT, false, 0, 0)
    }
    feed('a_pos', mesh.positions); feed('a_normal', mesh.normals); feed('a_colour', mesh.colours)
    gl.enable(gl.DEPTH_TEST); gl.clearColor(0, 0, 0, 0)

    let target: Quaternion4 | null = null, shown: Quaternion4 | null = null, start = 0, frame = 0
    const draw = () => {
      frame = 0
      const dpr = Math.min(window.devicePixelRatio || 1, 3)
      const w = Math.max(1, Math.round(el.clientWidth * dpr)), h = Math.max(1, Math.round(el.clientHeight * dpr))
      if (el.width !== w || el.height !== h) { el.width = w; el.height = h }
      gl.viewport(0, 0, w, h)
      if (target) shown = shown ? towards(shown, target, 0.3) : target
      const m = pose(shown, leanOnly && shown ? heading(shown) : start)
      gl.uniformMatrix3fv(gl.getUniformLocation(program, 'u_pose'), false, [m[0], m[3], m[6], m[1], m[4], m[7], m[2], m[5], m[8]])
      const fit = (axes ? 0.8 : 1.05) * Math.min(w, h * 1.25)            // the model is about 1.3 wide and 1.05 tall from this angle
      gl.uniform2f(gl.getUniformLocation(program, 'u_scale'), fit / w, fit / h)
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
      gl.drawArrays(gl.TRIANGLES, 0, mesh.positions.length / 3)
      if (target && shown && shown.some((v, i) => Math.abs(v - target![i]) > 1e-3 && Math.abs(v + target![i]) > 1e-3)) frame = requestAnimationFrame(draw)
    }
    const ask = () => { if (!frame) frame = requestAnimationFrame(draw) }
    const off = kit?.onMotion((q) => {
      if (!target) start = heading(q as Quaternion4)
      target = q as Quaternion4
      ask()
    })
    const recentre = () => { if (target) { start = heading(target); ask() } }
    el.addEventListener('click', recentre)
    window.addEventListener('resize', ask)
    draw()
    return () => { off?.(); el.removeEventListener('click', recentre); window.removeEventListener('resize', ask); if (frame) cancelAnimationFrame(frame) }
  }, [kit, leanOnly, axes])

  return <>
    <canvas ref={canvas} className={className} role="img" aria-label="The Determ kit" hidden={missing} />
    {missing && fallback}
  </>
}
