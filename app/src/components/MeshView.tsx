import { useEffect, useRef, useState } from 'react'
import { duration, when } from '../format'
import { KitError, type Recording } from '../kit/KitLink'
import { parseMesh, parseModel, type Mesh } from '../kit/meshfile'
import { getBytes } from '../kit/net'
import { Close, Reset, Spinner, WifiOff } from './Icons'

const VERT = `
attribute vec3 a_pos; attribute vec4 a_col;
uniform mat4 u_mvp;
varying vec3 v_col; varying vec3 v_pos;
void main() { v_col = a_col.rgb; v_pos = a_pos; gl_Position = u_mvp * vec4(a_pos, 1.0); }`
// The colours already carry the room's own light. A little shading from each triangle's slope gives the shape back.
const FRAG = (slopes: boolean) => `${slopes ? '#extension GL_OES_standard_derivatives : enable\n' : ''}
precision highp float;
varying vec3 v_col; varying vec3 v_pos;
void main() {
  ${slopes ? 'vec3 n = normalize(cross(dFdx(v_pos), dFdy(v_pos))); float light = 0.74 + 0.26 * abs(dot(n, normalize(vec3(0.35, 0.8, 0.45))));' : 'float light = 1.0;'}
  gl_FragColor = vec4(v_col * light, 1.0);
}`

// A photo-textured model is shown exactly as photographed.
const VERT_PHOTO = `
attribute vec3 a_pos; attribute vec2 a_uv;
uniform mat4 u_mvp;
varying vec2 v_uv;
void main() { v_uv = a_uv; gl_Position = u_mvp * vec4(a_pos, 1.0); }`
const FRAG_PHOTO = `
precision highp float;
uniform sampler2D u_tex;
varying vec2 v_uv;
void main() { gl_FragColor = vec4(texture2D(u_tex, v_uv).rgb, 1.0); }`

/** The largest picture this device should be handed: its own limit, and no more than 4096 so a phone keeps its memory. */
export const pictureSide = (side: number, deviceMost: number) => Math.min(side, deviceMost, 4096)

interface View { yaw: number; pitch: number; dist: number; pan: [number, number, number] }

function mvp(aspect: number, v: View, pivot: number[]): Float32Array {
  const f = 1 / Math.tan((50 * Math.PI) / 360), near = 0.05, far = 200
  const cy = Math.cos(v.yaw), sy = Math.sin(v.yaw), cp = Math.cos(v.pitch), sp = Math.sin(v.pitch)
  const r = [cy, sp * sy, -cp * sy, 0, 0, cp, sp, 0, sy, -sp * cy, cp * cy, 0]          // rotX(pitch) * rotY(yaw), column-major
  const c = [pivot[0] + v.pan[0], pivot[1] + v.pan[1], pivot[2] + v.pan[2]]
  const t = [-(r[0] * c[0] + r[4] * c[1] + r[8] * c[2]), -(r[1] * c[0] + r[5] * c[1] + r[9] * c[2]), -(r[2] * c[0] + r[6] * c[1] + r[10] * c[2]) - v.dist]
  const view = [...r, t[0], t[1], t[2], 1]
  const proj = [f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) / (near - far), -1, 0, 0, (2 * far * near) / (near - far), 0]
  const out = new Float32Array(16)
  for (let col = 0; col < 4; col++) for (let row = 0; row < 4; row++) {
    let s = 0
    for (let k = 0; k < 4; k++) s += proj[k * 4 + row] * view[col * 4 + k]
    out[col * 4 + row] = s
  }
  return out
}

/** Where to stand to see the whole model: outside it, a little above, looking in. */
const startView = (m: Mesh): View => ({ yaw: 0.6, pitch: 0.55, dist: Math.max(1, Math.hypot(m.size[0], m.size[2]) * 1.15 + m.size[1] * 0.4), pan: [0, 0, 0] })

/** The 3D model the kit built from a recording. One finger turns it, two fingers zoom and slide it. Walls facing
 *  away from you are left out, so a room can be looked into from outside like a doll's house. */
export function MeshView({ rec, ip, port, onClose }: { rec: Recording; ip: string | null; port: number; onClose: () => void }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [mesh, setMesh] = useState<Mesh | null>(null)
  const [problem, setProblem] = useState<string | null>(ip ? null : 'The 3D model needs the kit on the same Wi-Fi as this phone.')
  const reset = useRef<() => void>(() => {})

  useEffect(() => {
    if (!ip) return
    let gone = false
    const base = `http://${ip}:${port}/rec/${rec.name}`
    getBytes(`${base}/model.glb`).then(parseModel)               // the photo-textured model, where the kit made one
      .catch(() => getBytes(`${base}/mesh.bin`).then(parseMesh)) // otherwise the plain one, colour per corner
      .then((m) => { if (!gone) setMesh(m) })
      .catch((e) => { if (!gone) setProblem(e instanceof KitError ? e.message : 'The 3D model needs the kit on the same Wi-Fi as this phone.') })
    return () => { gone = true }
  }, [ip, port, rec.name])

  useEffect(() => {
    const el = canvas.current
    if (!mesh || !el) return
    const gl = el.getContext('webgl', { antialias: true })
    if (!gl) { setProblem('3D drawing is not available on this device'); return }
    const slopes = !!gl.getExtension('OES_standard_derivatives')
    const wide = !!gl.getExtension('OES_element_index_uint')
    const shader = (type: number, src: string) => { const s = gl.createShader(type)!; gl.shaderSource(s, src); gl.compileShader(s); return s }
    const photo = !!(mesh.uv && mesh.picture)
    const prog = gl.createProgram()!
    gl.attachShader(prog, shader(gl.VERTEX_SHADER, photo ? VERT_PHOTO : VERT))
    gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, photo ? FRAG_PHOTO : FRAG(slopes)))
    gl.linkProgram(prog); gl.useProgram(prog)

    // Phones without wide triangle numbers get each triangle's corners written out in full instead.
    let positions = mesh.positions, colours = mesh.colours, uv = mesh.uv
    if (!wide) {
      const n = mesh.indices.length
      positions = new Float32Array(n * 3); colours = new Uint8Array(photo ? 0 : n * 4); uv = photo ? new Float32Array(n * 2) : undefined
      for (let i = 0; i < n; i++) {
        const v = mesh.indices[i]
        positions.set(mesh.positions.subarray(v * 3, v * 3 + 3), i * 3)
        if (uv) uv.set(mesh.uv!.subarray(v * 2, v * 2 + 2), i * 2)
        else colours.set(mesh.colours.subarray(v * 4, v * 4 + 4), i * 4)
      }
    }
    const feed = (name: string, data: Float32Array | Uint8Array, size: number, type: number, normalised: boolean) => {
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW)
      const at = gl.getAttribLocation(prog, name); gl.enableVertexAttribArray(at); gl.vertexAttribPointer(at, size, type, normalised, 0, 0)
    }
    feed('a_pos', positions, 3, gl.FLOAT, false)
    if (photo) feed('a_uv', uv!, 2, gl.FLOAT, false)
    else feed('a_col', colours, 4, gl.UNSIGNED_BYTE, true)
    if (wide) { gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, mesh.indices, gl.STATIC_DRAW) }
    gl.enable(gl.DEPTH_TEST); gl.enable(gl.CULL_FACE); gl.cullFace(gl.BACK)
    gl.clearColor(0.059, 0.067, 0.082, 1)

    const pivot = [0, mesh.size[1] / 2, 0]
    let view = startView(mesh), frame = 0
    const draw = () => {
      frame = 0
      const dpr = Math.min(window.devicePixelRatio || 1, 2)
      const w = Math.max(1, Math.round(el.clientWidth * dpr)), h = Math.max(1, Math.round(el.clientHeight * dpr))
      if (el.width !== w || el.height !== h) { el.width = w; el.height = h }
      gl.viewport(0, 0, w, h)
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
      gl.uniformMatrix4fv(gl.getUniformLocation(prog, 'u_mvp'), false, mvp(w / h, view, pivot))
      if (wide) gl.drawElements(gl.TRIANGLES, mesh.indices.length, gl.UNSIGNED_INT, 0)
      else gl.drawArrays(gl.TRIANGLES, 0, mesh.indices.length)
    }
    const ask = () => { if (!frame) frame = requestAnimationFrame(draw) }

    let closed = false
    if (photo) {
      // A plain grey stands in until the picture has been decoded, then the model is drawn again with it.
      gl.bindTexture(gl.TEXTURE_2D, gl.createTexture())
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, 1, 1, 0, gl.RGB, gl.UNSIGNED_BYTE, new Uint8Array([120, 120, 120]))
      gl.uniform1i(gl.getUniformLocation(prog, 'u_tex'), 0)
      const url = URL.createObjectURL(new Blob([mesh.picture!.slice().buffer], { type: 'image/jpeg' }))
      const img = new Image()
      img.onload = () => {
        URL.revokeObjectURL(url)
        if (closed) return
        const side = pictureSide(Math.max(img.width, img.height), gl.getParameter(gl.MAX_TEXTURE_SIZE) as number)
        const small = document.createElement('canvas')
        small.width = small.height = side
        small.getContext('2d')!.drawImage(img, 0, 0, side, side)
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, small)
        gl.generateMipmap(gl.TEXTURE_2D)
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR)
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
        ask()
      }
      img.onerror = () => URL.revokeObjectURL(url)
      img.src = url
    }
    reset.current = () => { view = startView(mesh); ask() }

    const touches = new Map<number, { x: number; y: number }>()
    const two = () => { const [a, b] = [...touches.values()]; return { spread: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } }
    const down = (e: PointerEvent) => { touches.set(e.pointerId, { x: e.clientX, y: e.clientY }); el.setPointerCapture?.(e.pointerId) }
    const move = (e: PointerEvent) => {
      const was = touches.get(e.pointerId)
      if (!was) return
      const before = touches.size === 2 ? two() : null
      touches.set(e.pointerId, { x: e.clientX, y: e.clientY })
      if (touches.size === 1) {
        view.yaw += (e.clientX - was.x) * 0.008
        view.pitch = Math.max(-0.2, Math.min(1.55, view.pitch + (e.clientY - was.y) * 0.008))
      } else if (before && before.spread > 0) {
        const now = two()
        view.dist = Math.max(0.3, Math.min(60, view.dist * (before.spread / now.spread)))
        const k = (view.dist * 1.1) / Math.max(el.clientHeight, 1)                 // screen pixels to metres at the pivot
        const dx = -(now.x - before.x) * k, dy = (now.y - before.y) * k
        const cy = Math.cos(view.yaw), sy = Math.sin(view.yaw), cp = Math.cos(view.pitch), sp = Math.sin(view.pitch)
        view.pan = [view.pan[0] + cy * dx + sp * sy * dy, view.pan[1] + cp * dy, view.pan[2] + sy * dx - sp * cy * dy]
      }
      ask()
    }
    const up = (e: PointerEvent) => { touches.delete(e.pointerId) }
    el.addEventListener('pointerdown', down); el.addEventListener('pointermove', move)
    el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up)
    window.addEventListener('resize', ask)
    draw()
    return () => {
      closed = true
      if (frame) cancelAnimationFrame(frame)
      el.removeEventListener('pointerdown', down); el.removeEventListener('pointermove', move)
      el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up)
      window.removeEventListener('resize', ask)
      gl.getExtension('WEBGL_lose_context')?.loseContext()            // hand the memory back at once
    }
  }, [mesh])

  const metres = (v: number) => v.toFixed(1)
  return (
    <div className="player mesh-view" role="dialog" aria-modal="true" aria-label="3D model">
      <header className="topbar">
        <h1>3D model <span className="muted">{duration(rec.seconds)} · {when(rec.name)}</span></h1>
        <button className="close" onClick={onClose}><Close size={18} />Close</button>
      </header>
      <div className="stage">
        {problem ? (
          <div className="preview empty tall"><span className="ico"><WifiOff /></span><span>{problem}</span></div>
        ) : !mesh ? (
          <div className="preview empty tall"><Spinner /><span>Getting the 3D model from the kit…</span></div>
        ) : (
          <div className="preview tall">
            <canvas ref={canvas} role="img" aria-label="3D model of the recording" style={{ touchAction: 'none' }} />
            <button className="secondary overlay-btn" onClick={() => reset.current()}><Reset size={18} />Reset view</button>
          </div>
        )}
        {mesh && !problem && (
          <p className="muted">
            {`${metres(mesh.size[0])} × ${metres(mesh.size[2])} m across, ${metres(mesh.size[1])} m high · ${(mesh.indices.length / 3).toLocaleString()} triangles. `}
            One finger turns it, two fingers zoom and slide.
          </p>
        )}
      </div>
    </div>
  )
}
