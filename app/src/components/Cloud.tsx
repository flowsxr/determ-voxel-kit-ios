import { useEffect, useRef, useState } from 'react'
import { getBytes, getJson } from '../kit/net'
import { Reset } from './Icons'
import { cloudPoints, colourProjection, parsePair, type Calibration } from '../kit/cloud'

const VERT = `
attribute vec3 a_pos;
uniform mat4 u_mvp; uniform float u_size;
uniform mat3 u_r; uniform vec3 u_t; uniform vec2 u_f; uniform vec2 u_c; uniform vec3 u_k;
varying vec2 v_uv; varying float v_ok;
void main() {
  vec3 pc = u_r * a_pos + u_t;                       // the point as the colour camera sees it
  vec2 n = pc.xy / pc.z; float r2 = dot(n, n);
  v_uv = u_f * n * (1.0 + u_k.x * r2 + u_k.y * r2 * r2 + u_k.z * r2 * r2 * r2) + u_c;
  v_ok = (pc.z > 0.0 && v_uv.x > 0.0 && v_uv.x < 1.0 && v_uv.y > 0.0 && v_uv.y < 1.0) ? 1.0 : 0.0;
  // The camera sits upside down in the kit (half a turn about the view axis), and GL has y up and looks down -z.
  gl_Position = u_mvp * vec4(-a_pos.x, a_pos.y, -a_pos.z, 1.0);
  gl_PointSize = u_size / max(gl_Position.w, 0.3);
}`
const FRAG = `
precision mediump float;
uniform sampler2D u_tex; varying vec2 v_uv; varying float v_ok;
void main() { gl_FragColor = v_ok > 0.5 ? texture2D(u_tex, v_uv) : vec4(0.32, 0.34, 0.4, 1.0); }`

const START = { yaw: 0, pitch: 0, dist: 1.5 }
const PIVOT = 1.5                                        // metres in front of the kit: what the view turns around

function mvp(aspect: number, v: typeof START): Float32Array {
  const f = 1 / Math.tan((60 * Math.PI) / 360), near = 0.05, far = 40
  const cy = Math.cos(v.yaw), sy = Math.sin(v.yaw), cp = Math.cos(v.pitch), sp = Math.sin(v.pitch)
  // view = translate(0,0,-dist) * rotX(pitch) * rotY(yaw) * translate(0,0,PIVOT), written out, column-major
  const r = [cy, sp * sy, -cp * sy, 0, 0, cp, sp, 0, sy, -sp * cy, cp * cy, 0]
  const tx = r[8] * PIVOT, ty = r[9] * PIVOT, tz = r[10] * PIVOT - v.dist
  const view = [...r, tx, ty, tz, 1]
  const proj = [f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, (2 * far * near) / (near - far), 0]
  const out = new Float32Array(16)
  for (let c = 0; c < 4; c++) for (let rr = 0; rr < 4; rr++) {
    let s = 0
    for (let k = 0; k < 4; k++) s += proj[k * 4 + rr] * view[c * 4 + k]
    out[c * 4 + rr] = s
  }
  return out
}

interface Props { ip: string; port: number; range: number; pointSize: number; resetSignal: number; onReset: () => void }

/** A live coloured point cloud from the kit's depth and colour pictures. Drag to turn, pinch to zoom. */
export function Cloud({ ip, port, range, pointSize, resetSignal, onReset }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const settings = useRef({ range, pointSize })
  const view = useRef({ ...START })
  const redraw = useRef<() => void>(() => {})
  const [problem, setProblem] = useState<string | null>(null)

  useEffect(() => { settings.current = { range, pointSize }; redraw.current() }, [range, pointSize])
  useEffect(() => { view.current = { ...START }; redraw.current() }, [resetSignal])

  useEffect(() => {
    const el = canvas.current!
    const gl = el.getContext('webgl', { antialias: false })
    let stopped = false
    let calib: Calibration | null = null
    let last: { depth: Uint16Array; w: number; h: number } | null = null
    let count = 0
    let scratch: Float32Array | undefined
    const base = `http://${ip}:${port}`

    let draw = () => {}
    if (gl) {
      const shader = (type: number, src: string) => { const s = gl.createShader(type)!; gl.shaderSource(s, src); gl.compileShader(s); return s }
      const prog = gl.createProgram()!
      gl.attachShader(prog, shader(gl.VERTEX_SHADER, VERT)); gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, FRAG))
      gl.linkProgram(prog); gl.useProgram(prog)
      const U = (n: string) => gl.getUniformLocation(prog, n)
      const buf = gl.createBuffer()
      gl.bindBuffer(gl.ARRAY_BUFFER, buf)
      const aPos = gl.getAttribLocation(prog, 'a_pos')
      gl.enableVertexAttribArray(aPos); gl.vertexAttribPointer(aPos, 3, gl.FLOAT, false, 0, 0)
      gl.bindTexture(gl.TEXTURE_2D, gl.createTexture())
      for (const [k, v] of [[gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR]]) gl.texParameteri(gl.TEXTURE_2D, k, v)
      gl.enable(gl.DEPTH_TEST)
      gl.clearColor(0.059, 0.067, 0.082, 1)

      const upload = () => {
        if (!last || !calib) return
        const pts = cloudPoints(last.depth, last.w, last.h, calib, settings.current.range, scratch)
        scratch = pts.positions; count = pts.count
        gl.bufferData(gl.ARRAY_BUFFER, pts.positions.subarray(0, count * 3), gl.DYNAMIC_DRAW)
      }
      draw = () => {
        if (stopped) return
        const dpr = Math.min(window.devicePixelRatio || 1, 2)
        const w = Math.round(el.clientWidth * dpr), h = Math.round(el.clientHeight * dpr)
        if (el.width !== w || el.height !== h) { el.width = w; el.height = h }
        gl.viewport(0, 0, w, h)
        gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
        if (!calib || count === 0) return
        const c = colourProjection(calib)
        gl.uniformMatrix4fv(U('u_mvp'), false, mvp(w / Math.max(h, 1), view.current))
        gl.uniform1f(U('u_size'), settings.current.pointSize * dpr * 2)
        const r = c.r
        gl.uniformMatrix3fv(U('u_r'), false, new Float32Array([r[0], r[3], r[6], r[1], r[4], r[7], r[2], r[5], r[8]]))
        gl.uniform3fv(U('u_t'), c.t); gl.uniform2fv(U('u_f'), c.f); gl.uniform2fv(U('u_c'), c.c); gl.uniform3fv(U('u_k'), c.k)
        gl.drawArrays(gl.POINTS, 0, count)
      }
      redraw.current = () => { upload(); draw() }
    } else {
      setProblem('3D view is not available on this device')
    }

    async function loop() {
      while (!stopped) {
        try {
          if (!calib) calib = await getJson<Calibration>(`${base}/calib.json`)
          const pair = parsePair(await getBytes(`${base}/pair.bin?t=${Date.now()}`))
          if (pair && gl && !stopped) {
            const picture = await createImageBitmap(new Blob([pair.jpeg as BlobPart], { type: 'image/jpeg' }))
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, picture)
            picture.close()
            last = pair
            redraw.current()
          }
          if (gl) setProblem(null)
          await new Promise((r) => setTimeout(r, 200))
        } catch {
          if (stopped) return
          setProblem('3D view needs the kit on the same Wi-Fi as this phone')
          await new Promise((r) => setTimeout(r, 2000))
        }
      }
    }
    void loop()

    // one finger turns, two fingers zoom
    const touches = new Map<number, { x: number; y: number }>()
    const spread = () => { const [a, b] = [...touches.values()]; return Math.hypot(a.x - b.x, a.y - b.y) }
    const down = (e: PointerEvent) => { touches.set(e.pointerId, { x: e.clientX, y: e.clientY }); el.setPointerCapture?.(e.pointerId) }
    const move = (e: PointerEvent) => {
      const was = touches.get(e.pointerId)
      if (!was) return
      const before = touches.size === 2 ? spread() : 0
      touches.set(e.pointerId, { x: e.clientX, y: e.clientY })
      const v = view.current
      if (touches.size === 1) {
        v.yaw += (e.clientX - was.x) * 0.008
        v.pitch = Math.max(-1.4, Math.min(1.4, v.pitch + (e.clientY - was.y) * 0.008))
      } else if (touches.size === 2 && before > 0) {
        v.dist = Math.max(0.2, Math.min(12, v.dist * (before / spread())))
      }
      draw()
    }
    const up = (e: PointerEvent) => { touches.delete(e.pointerId) }
    el.addEventListener('pointerdown', down); el.addEventListener('pointermove', move)
    el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up)
    const onResize = () => draw()
    window.addEventListener('resize', onResize)
    return () => {
      stopped = true
      redraw.current = () => {}
      el.removeEventListener('pointerdown', down); el.removeEventListener('pointermove', move)
      el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up)
      window.removeEventListener('resize', onResize)
    }
  }, [ip, port])

  return (
    <div className="preview cloud">
      <canvas ref={canvas} role="img" aria-label="Live 3D view from the kit" style={{ touchAction: 'none' }} />
      {problem ? <div className="overlay">{problem}</div> : <span className="live" aria-hidden="true">Live</span>}
      <button className="secondary overlay-btn" onClick={onReset}><Reset size={18} />Reset view</button>
    </div>
  )
}
