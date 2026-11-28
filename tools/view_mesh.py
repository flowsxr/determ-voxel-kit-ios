#!/usr/bin/env python3
"""View a refined scan mesh (scans/*_mesh.ply, made by refine_scan.py) in the browser.

    python3 tools/view_mesh.py [scans/room_XXXX_mesh.ply] [--port 8767]

With no file it shows the newest mesh. Then open http://127.0.0.1:8767
Drag to orbit, scroll to zoom, shift-drag to pan. Needs only numpy.
"""
import argparse
import glob
import os
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

TYPES = {"float": "<f4", "float32": "<f4", "double": "<f8", "float64": "<f8", "uchar": "u1", "uint8": "u1",
         "int": "<i4", "int32": "<i4", "uint": "<u4", "uint32": "<u4", "short": "<i2", "ushort": "<u2"}


def read_ply(path):
    """Binary little-endian PLY with triangle faces -> positions, normals, colours, indices."""
    with open(path, "rb") as f:
        elems, cur = [], None
        while True:
            p = f.readline().decode().split()
            if p[0] == "format" and p[1] != "binary_little_endian":
                raise ValueError("only binary little-endian PLY is supported")
            if p[0] == "element":
                cur = {"name": p[1], "count": int(p[2]), "props": []}
                elems.append(cur)
            elif p[0] == "property":
                cur["props"].append(p[1:])
            elif p[0] == "end_header":
                break
        data = {}
        for e in elems:
            if e["name"] == "face":
                lp = e["props"][0]                        # list <count type> <index type> vertex_indices
                dt = np.dtype([("n", TYPES[lp[1]]), ("i", TYPES[lp[2]], 3)])
            else:
                dt = np.dtype([(p[1], TYPES[p[0]]) for p in e["props"]])
            data[e["name"]] = np.frombuffer(f.read(dt.itemsize * e["count"]), dt)
    v, tri = data["vertex"], data["face"]["i"].astype("<u4")
    pos = np.stack([v["x"], v["y"], v["z"]], 1).astype("<f4")
    if "nx" in v.dtype.names:
        nrm = np.stack([v["nx"], v["ny"], v["nz"]], 1).astype("<f4")
    else:
        nrm = np.zeros_like(pos)
        fn = np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]])
        for k in range(3):
            np.add.at(nrm, tri[:, k], fn)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    if "red" in v.dtype.names:
        col = np.stack([v["red"], v["green"], v["blue"], np.full(len(v), 255, np.uint8)], 1).astype(np.uint8)
    else:
        col = np.full((len(v), 4), 200, np.uint8)
    return pos, nrm, col, tri


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Refined scan</title>
<style>
 html,body{height:100%;margin:0;background:#0d0f12;color:#e8e8ea;font:14px/1.4 -apple-system,system-ui,sans-serif}
 header{position:fixed;top:0;left:0;right:0;padding:10px 16px;display:flex;gap:16px;align-items:center;flex-wrap:wrap;background:#0d0f12cc}
 h1{font-size:15px;margin:0} #info{color:#a8abb5} canvas{display:block;width:100vw;height:100vh;cursor:grab;touch-action:none}
 button,label{font:inherit;color:inherit} button{background:#23252c;border:1px solid #3a3d47;border-radius:6px;padding:4px 10px;cursor:pointer}
</style></head><body>
<header><h1>Refined scan</h1><span id="info">loading…</span>
 <label><input type="checkbox" id="colour" checked> colour</label>
 <label><input type="checkbox" id="orbit"> orbit</label>
 <button id="top">Top view</button><button id="reset">Reset view</button></header>
<canvas id="gl"></canvas>
<script>
const $=id=>document.getElementById(id), cv=$('gl'), gl=cv.getContext('webgl2',{antialias:true});
const VS=`#version 300 es
layout(location=0) in vec3 aPos; layout(location=1) in vec3 aNorm; layout(location=2) in vec4 aCol;
uniform mat3 uRot; uniform mat4 uProj; uniform vec3 uPivot; uniform vec2 uPan; uniform float uDist;
out vec3 vCol; out vec3 vN; out float vZ;
void main(){ vec3 p=uRot*(aPos-uPivot); p.xy+=uPan; p.z-=uDist; vN=uRot*aNorm; vCol=aCol.rgb; vZ=-p.z; gl_Position=uProj*vec4(p,1.); }`;
const FS=`#version 300 es
precision mediump float; in vec3 vCol; in vec3 vN; in float vZ; uniform float uColour; uniform float uFar; out vec4 o;
void main(){ vec3 n=normalize(vN); float head=abs(n.z), key=abs(dot(n,normalize(vec3(0.4,0.8,0.45))));
  vec3 base=mix(vec3(0.78,0.79,0.82),vCol,uColour);
  vec3 c=base*(0.48+0.40*head+0.30*key);
  float fog=clamp(vZ/uFar,0.,1.); o=vec4(mix(c,vec3(0.051,0.059,0.071),fog*fog*0.6),1.); }`;
function sh(t,s){const x=gl.createShader(t);gl.shaderSource(x,s);gl.compileShader(x);if(!gl.getShaderParameter(x,gl.COMPILE_STATUS))console.error(gl.getShaderInfoLog(x));return x}
const pr=gl.createProgram();gl.attachShader(pr,sh(gl.VERTEX_SHADER,VS));gl.attachShader(pr,sh(gl.FRAGMENT_SHADER,FS));gl.linkProgram(pr);gl.useProgram(pr);
const U=n=>gl.getUniformLocation(pr,n);
let nTri=0,pivot=[0,0,0],radius=3,yaw=0.6,pitch=0.45,dist=6,pan=[0,0];
function home(){yaw=0.6;pitch=0.45;dist=radius*2.2;pan=[0,0]}
(async()=>{
  const buf=await(await fetch('/mesh.bin')).arrayBuffer(), dv=new DataView(buf), nv=dv.getUint32(0,true), nt=dv.getUint32(4,true);
  let o=8; const pos=new Float32Array(buf,o,nv*3); o+=nv*12; const nrm=new Float32Array(buf,o,nv*3); o+=nv*12;
  const col=new Uint8Array(buf,o,nv*4); o+=nv*4; const idx=new Uint32Array(buf,o,nt*3);
  const mk=(loc,data,size,type,norm)=>{gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ARRAY_BUFFER,data,gl.STATIC_DRAW);gl.enableVertexAttribArray(loc);gl.vertexAttribPointer(loc,size,type,norm,0,0)};
  mk(0,pos,3,gl.FLOAT,false);mk(1,nrm,3,gl.FLOAT,false);mk(2,col,4,gl.UNSIGNED_BYTE,true);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ELEMENT_ARRAY_BUFFER,idx,gl.STATIC_DRAW);
  let lo=[1e9,1e9,1e9],hi=[-1e9,-1e9,-1e9];for(let i=0;i<nv*3;i++){const k=i%3;if(pos[i]<lo[k])lo[k]=pos[i];if(pos[i]>hi[k])hi[k]=pos[i]}
  pivot=lo.map((v,k)=>(v+hi[k])/2); radius=Math.hypot(hi[0]-lo[0],hi[1]-lo[1],hi[2]-lo[2])/2; home(); nTri=nt;
  $('info').textContent=`${nt.toLocaleString()} triangles · ${(hi[0]-lo[0]).toFixed(1)} × ${(hi[1]-lo[1]).toFixed(1)} × ${(hi[2]-lo[2]).toFixed(1)} m · drag to orbit, scroll to zoom, shift-drag to pan`;
})();
$('reset').onclick=home; $('top').onclick=()=>{yaw=0;pitch=1.55;pan=[0,0];dist=radius*2.4};
let drag=null;
cv.onpointerdown=e=>{drag=[e.clientX,e.clientY];cv.setPointerCapture(e.pointerId);$('orbit').checked=false};
cv.onpointerup=()=>drag=null;
cv.onpointermove=e=>{if(!drag)return;const dx=e.clientX-drag[0],dy=e.clientY-drag[1];drag=[e.clientX,e.clientY];
  if(e.shiftKey){pan[0]+=dx*dist/900;pan[1]-=dy*dist/900}else{yaw+=dx*0.006;pitch=Math.max(-1.55,Math.min(1.55,pitch+dy*0.006))}};
cv.addEventListener('wheel',e=>{e.preventDefault();dist=Math.max(0.1,dist*Math.exp(e.deltaY*0.0015))},{passive:false});
gl.enable(gl.DEPTH_TEST);
let tp=performance.now();
function draw(t){const dt=(t-tp)/1000;tp=t;if($('orbit').checked)yaw+=dt*0.3;
  const w=cv.clientWidth*devicePixelRatio|0,h=cv.clientHeight*devicePixelRatio|0;if(cv.width!==w||cv.height!==h){cv.width=w;cv.height=h}
  gl.viewport(0,0,w,h);gl.clearColor(0.051,0.059,0.071,1);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
  if(nTri){const cy=Math.cos(yaw),sy=Math.sin(yaw),cx=Math.cos(pitch),sx=Math.sin(pitch);
    gl.uniformMatrix3fv(U('uRot'),false,[cy,sx*sy,-cx*sy, 0,cx,sx, sy,-sx*cy,cx*cy]);
    const f=1/Math.tan(0.4),near=0.05,far=200,a=w/h;
    gl.uniformMatrix4fv(U('uProj'),false,[f/a,0,0,0, 0,f,0,0, 0,0,(far+near)/(near-far),-1, 0,0,2*far*near/(near-far),0]);
    gl.uniform3fv(U('uPivot'),pivot);gl.uniform2fv(U('uPan'),pan);gl.uniform1f(U('uDist'),dist);
    gl.uniform1f(U('uColour'),$('colour').checked?1:0);gl.uniform1f(U('uFar'),dist+radius*1.6);
    gl.drawElements(gl.TRIANGLES,nTri*3,gl.UNSIGNED_INT,0)}
  requestAnimationFrame(draw)}
requestAnimationFrame(draw);
</script></body></html>"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mesh", nargs="?", help="mesh .ply (default: newest scans/*_mesh.ply)")
    ap.add_argument("--port", type=int, default=8767)
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = a.mesh or max(glob.glob(os.path.join(here, "scans", "*_mesh.ply")), key=os.path.getmtime, default=None)
    if not path:
        raise SystemExit("no mesh found; run refine_scan.py first")
    pos, nrm, col, tri = read_ply(path)
    blob = struct.pack("<II", len(pos), len(tri)) + pos.tobytes() + nrm.tobytes() + col.tobytes() + tri.tobytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body, ctype = (blob, "application/octet-stream") if self.path == "/mesh.bin" else (PAGE.encode(), "text/html; charset=utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    print(f"Showing {os.path.basename(path)} ({len(tri):,} triangles) on http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
