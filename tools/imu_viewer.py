#!/usr/bin/env python3
"""Live IMU tilt view for a Determ Voxel dev kit: a 3D model of the unit that follows the real one.

    python3 tools/imu_viewer.py [--host 192.168.2.2] [--port 8766]

Then open http://127.0.0.1:8766

The Orbbec Femto Bolt inside the kit has an accelerometer and gyroscope, but Determ's Flowbit client
does not use them and the camera only lets one program open it. So while this runs it STOPS the Flowbit
container on the kit (no RGB/depth stream, voxel_viewer.py pauses) and starts it again on exit (Ctrl+C).

Orientation is a Mahony filter: gyroscope for fast motion, accelerometer (gravity) to keep tilt honest.
There is no magnetometer, so rotation about the vertical (yaw) slowly drifts.
"""
import argparse
import atexit
import json
import math
import os
import signal
import stat
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USER, PASSWORD = "determtech", "determtech"          # vendor default login of the kit
CLIENT_DIR = "/home/determtech/determ_flowbit_client_1.5.0"
IMAGE, FLOWBIT, NAME = "determtech/determ_flowbit_client:1.5.0", "determ_flowbit_client", "imu_stream"

# Runs on the kit, inside a throw-away container made from the Flowbit image (it has the Orbbec SDK).
KIT_SCRIPT = r'''
import ctypes as C, sys, time, collections
ob = C.CDLL("libOrbbecSDK.so.2.9.3")
P = C.c_void_p; EP = C.POINTER(P)
class V3(C.Structure): _fields_ = [("x", C.c_float), ("y", C.c_float), ("z", C.c_float)]
def fn(name, res, *args):
    f = getattr(ob, name); f.restype = res; f.argtypes = list(args); return f
errmsg = fn("ob_error_get_message", C.c_char_p, P)
def call(name, res, argt, *a):
    e = P(); r = fn(name, res, *argt, EP)(*a, C.byref(e))
    if e.value: raise RuntimeError(name + ": " + errmsg(e).decode(errors="replace"))
    return r
ctx = call("ob_create_context", P, [])
lst = call("ob_query_device_list", P, [P], ctx)
if not call("ob_device_list_get_count", C.c_uint32, [P], lst):
    print("E no camera found", flush=True); sys.exit(1)
dev = call("ob_device_list_get_device", P, [P, C.c_uint32], lst, 0)
q = collections.deque(maxlen=4000)
CB = C.CFUNCTYPE(None, P, P)
ts = fn("ob_frame_get_timestamp_us", C.c_uint64, P, EP)
delf = fn("ob_delete_frame", None, P, EP)
val = {"A": fn("ob_accel_frame_get_value", V3, P, EP), "G": fn("ob_gyro_frame_get_value", V3, P, EP)}
tmp = fn("ob_accel_frame_get_temperature", C.c_float, P, EP)
def mk(tag):
    def cb(frame, _):
        e = P(); v = val[tag](frame, C.byref(e)); t = ts(frame, C.byref(e))
        extra = " %.1f" % tmp(frame, C.byref(e)) if tag == "A" else ""
        q.append("%s %d %.5f %.5f %.5f%s" % (tag, t, v.x, v.y, v.z, extra)); delf(frame, C.byref(e))
    return CB(cb)
keep = []
WANT = 8                                  # OBIMUSampleRate value for 200 Hz
for tag, kind, rate_fn in (("A", 4, "ob_accel_stream_profile_get_sample_rate"), ("G", 5, "ob_gyro_stream_profile_get_sample_rate")):
    s = call("ob_device_get_sensor", P, [P, C.c_int], dev, kind)
    pl = call("ob_sensor_get_stream_profile_list", P, [P], s)
    n = call("ob_stream_profile_list_get_count", C.c_uint32, [P], pl)
    profs = [call("ob_stream_profile_list_get_profile", P, [P, C.c_int], pl, i) for i in range(n)]
    rates = [call(rate_fn, C.c_int, [P], p) for p in profs]
    pick = rates.index(WANT) if WANT in rates else 0
    cb = mk(tag); keep.append((s, cb))
    call("ob_sensor_start", None, [P, P, CB, P], s, profs[pick], cb, None)
    print("I %s profile %d of %d, rate code %d" % (tag, pick, n, rates[pick]), flush=True)
end = time.time() + 3600                   # safety stop after an hour
while time.time() < end:
    out = []
    while q: out.append(q.popleft())
    if out: sys.stdout.write("\n".join(out) + "\n"); sys.stdout.flush()
    time.sleep(0.008)
'''


def qmul(a, b):
    return (a[0]*b[0]-a[1]*b[1]-a[2]*b[2]-a[3]*b[3], a[0]*b[1]+a[1]*b[0]+a[2]*b[3]-a[3]*b[2],
            a[0]*b[2]-a[1]*b[3]+a[2]*b[0]+a[3]*b[1], a[0]*b[3]+a[1]*b[2]-a[2]*b[1]+a[3]*b[0])


class Fusion:
    """Mahony filter. q rotates body (IMU) coordinates into a world frame whose z axis points up."""

    def __init__(self):
        self.q = None
        self.accel = (0.0, 0.0, 0.0)
        self.gyro = (0.0, 0.0, 0.0)
        self.temp = None
        self.last_t = None
        self.count = 0
        self.rate = 0.0
        self._t0, self._n0 = time.time(), 0
        self.updated = 0.0
        self.msg = "starting"
        self.bias = [0.0, 0.0, 0.0]        # gyro offset, measured whenever the unit sits still
        self.scale = 1.0                   # 1 = gyro reports rad/s, pi/180 = deg/s (detected from motion)
        self.unit = "rad/s (assumed)"
        self._recent = []
        self._win = None                   # (start time, accel direction at start, summed tilt rotation)
        self._ratios = []

    def up_body(self):                     # world "up" expressed in body coordinates, from q
        w, x, y, z = self.q
        return (2*(x*z - w*y), 2*(y*z + w*x), w*w - x*x - y*y + z*z)

    def on_accel(self, a, temp):
        self.accel, self.temp = a, temp
        n = math.sqrt(sum(c*c for c in a))
        if self.q is None and n > 5:       # start level with gravity: shortest rotation taking measured up to +z
            u = [c / n for c in a]
            w = 1 + u[2]
            if w < 1e-6:
                self.q = (0.0, 1.0, 0.0, 0.0)
            else:
                q = (w, u[1], -u[0], 0.0)
                m = math.sqrt(sum(c*c for c in q))
                self.q = tuple(c / m for c in q)

    def on_gyro(self, t_us, g):
        self.gyro = g
        self.count += 1
        now = time.time()
        if now - self._t0 >= 1:
            self.rate = (self.count - self._n0) / (now - self._t0)
            self._t0, self._n0 = now, self.count
        step = 0 if self.last_t is None else t_us - self.last_t
        self.last_t = t_us
        dt = step / 1e3 if step < 200 else step / 1e6     # this SDK build reports the "us" timestamp in milliseconds
        if self.q is None or not 0 < dt < 0.2:
            return
        a = self.accel
        n = math.sqrt(sum(c*c for c in a))
        # gyro offset: when the last second of readings barely varies, the unit is at rest and the mean is pure bias
        self._recent.append(g)
        if len(self._recent) >= 200:
            mean = [sum(r[i] for r in self._recent) / len(self._recent) for i in range(3)]
            spread = max(max(abs(r[i] - mean[i]) for r in self._recent) for i in range(3))
            if spread < 0.01 / self.scale * 0.6:
                self.bias = mean
            self._recent = []
        raw = [g[i] - self.bias[i] for i in range(3)]
        self._detect_unit(raw, a, n, dt)
        wx, wy, wz = (c * self.scale for c in raw)
        if abs(n - 9.81) < 1.5:            # only trust the accelerometer when it is measuring roughly gravity alone
            v = self.up_body()
            ax, ay, az = (c / n for c in a)
            kp = 2.0
            wx += kp * (ay*v[2] - az*v[1])
            wy += kp * (az*v[0] - ax*v[2])
            wz += kp * (ax*v[1] - ay*v[0])
        ang = math.sqrt(wx*wx + wy*wy + wz*wz) * dt
        if ang > 1e-9:
            s = math.sin(ang / 2) / (ang / dt)
            q = qmul(self.q, (math.cos(ang / 2), wx*s, wy*s, wz*s))
            m = math.sqrt(sum(c*c for c in q))
            self.q = tuple(c / m for c in q)
        self.updated = now

    def _detect_unit(self, raw, a, n, dt):
        """Compare how far gravity swung (accelerometer) with the gyro's own total over half a second."""
        if self.unit.endswith("(measured)") or abs(n - 9.81) > 2.5:
            self._win = None
            return
        u = [c / n for c in a]
        perp = [raw[i] - sum(raw[j] * u[j] for j in range(3)) * u[i] for i in range(3)]   # tilt part only
        if self._win is None:
            self._win = [0.0, u, [0.0, 0.0, 0.0]]
        w = self._win
        w[0] += dt
        for i in range(3):
            w[2][i] += perp[i] * dt
        if w[0] >= 0.5:
            swing = math.acos(max(-1, min(1, sum(u[i] * w[1][i] for i in range(3)))))
            gyro = math.sqrt(sum(c * c for c in w[2]))
            if swing > 0.2 and gyro > 1e-6:
                self._ratios.append(swing / gyro)
                if len(self._ratios) >= 4:
                    r = sorted(self._ratios)[len(self._ratios) // 2]
                    self.scale = math.pi / 180 if r < 0.15 else 1.0
                    self.unit = ("deg/s" if r < 0.15 else "rad/s") + " (measured)"
            self._win = None

    def state(self):
        d = {"msg": self.msg, "rate_hz": round(self.rate), "accel": [round(c, 2) for c in self.accel],
             "gyro_dps": [round(math.degrees((self.gyro[i] - self.bias[i]) * self.scale), 1) for i in range(3)],
             "gyro_unit": self.unit, "temp_c": self.temp,
             "stale": time.time() - self.updated > 1.0}
        if self.q:
            u = self.up_body()
            d["q"] = [round(c, 5) for c in self.q]
            d["tilt_deg"] = round(math.degrees(math.acos(max(-1, min(1, u[2])))), 1)
        return d


class Kit:
    def __init__(self, host, fusion):
        self.host, self.f = host, fusion
        fd, self.askpass = tempfile.mkstemp(prefix="askpass-", suffix=".sh")
        os.write(fd, ("#!/bin/sh\necho %s\n" % PASSWORD).encode())
        os.close(fd)
        os.chmod(self.askpass, stat.S_IRWXU)
        self.proc = None
        self.stopping = False

    def ssh(self, command, **kw):
        env = dict(os.environ, SSH_ASKPASS=self.askpass, SSH_ASKPASS_REQUIRE="force")
        return subprocess.Popen(
            ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", "PreferredAuthentications=password",
             "-o", "PubkeyAuthentication=no", "-o", "ConnectTimeout=8", f"{USER}@{self.host}", command],
            env=env, **kw)

    def run(self):
        up = self.ssh("cat > /tmp/imu_stream.py", stdin=subprocess.PIPE)
        up.communicate(KIT_SCRIPT.encode())
        if up.returncode:
            self.f.msg = "could not reach the kit over SSH"
            return
        self.f.msg = "stopping Flowbit client, starting IMU"
        remote = (f"docker kill {NAME} >/dev/null 2>&1; docker stop -t 5 {FLOWBIT} >/dev/null; "
                  f"docker run --rm --name {NAME} --privileged -v /tmp:/tmp -u root --entrypoint python3 "
                  f"-w {CLIENT_DIR} -e LD_LIBRARY_PATH={CLIENT_DIR} {IMAGE} -u /tmp/imu_stream.py 2>&1")
        self.proc = self.ssh(remote, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
        for raw in self.proc.stdout:
            p = raw.decode(errors="replace").split()
            try:
                if p and p[0] == "A":
                    self.f.on_accel((float(p[2]), float(p[3]), float(p[4])), float(p[5]))
                    self.f.msg = "live"
                elif p and p[0] == "G":
                    self.f.on_gyro(int(p[1]), (float(p[2]), float(p[3]), float(p[4])))
                elif p and p[0] in ("I", "E"):
                    print("kit:", " ".join(p[1:]), flush=True)
                    if p[0] == "E":
                        self.f.msg = " ".join(p[1:])
            except (ValueError, IndexError):
                pass
        if not self.stopping:
            self.f.msg = "IMU stream ended"

    def cleanup(self):
        if self.stopping:
            return
        self.stopping = True
        print("Restoring the Flowbit client on the kit…", flush=True)
        if self.proc:
            self.proc.kill()
        self.ssh(f"docker kill {NAME} >/dev/null 2>&1; docker start {FLOWBIT}", stdout=subprocess.DEVNULL).wait(timeout=40)
        os.unlink(self.askpass)


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Determ Voxel IMU</title>
<style>
 body{margin:0;background:#101114;color:#e8e8ea;font:14px/1.5 -apple-system,system-ui,sans-serif}
 header{padding:12px 16px;border-bottom:1px solid #2a2c33;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
 h1{font-size:16px;margin:0} #msg{color:#6fdc8c} #msg.bad{color:#ff6b6b}
 main{display:grid;grid-template-columns:3fr minmax(240px,1fr);gap:12px;padding:12px}
 canvas{width:100%;height:80vh;display:block;background:#0b0c0f;border:1px solid #2a2c33;border-radius:8px}
 aside{background:#17181d;border:1px solid #2a2c33;border-radius:8px;padding:14px}
 dt{color:#a8abb5;margin-top:10px} dd{margin:0;font-variant-numeric:tabular-nums;font-size:16px}
 p{color:#a8abb5} button{font:inherit;color:inherit;background:#23252c;border:1px solid #3a3d47;border-radius:6px;padding:4px 10px;cursor:pointer}
 .x{color:#ff6b6b}.y{color:#6fdc8c}.z{color:#7aa8ff}
 @media(max-width:800px){main{grid-template-columns:1fr}}
</style></head><body>
<header><h1>Determ Voxel dev kit &mdash; IMU</h1><span id="msg">connecting…</span>
 <button id="front">Lens is on the other side</button><button id="zero">Face me (reset heading)</button></header>
<main><canvas id="gl"></canvas>
<aside><dl>
 <dt>Tilt from upright</dt><dd id="tilt">–</dd>
 <dt>Accelerometer (m/s²) <span class="x">x</span> <span class="y">y</span> <span class="z">z</span></dt><dd id="acc">–</dd>
 <dt>Gyroscope (°/s) <span id="gu" style="font-size:12px"></span></dt><dd id="gyr">–</dd>
 <dt>Sample rate</dt><dd id="rate">–</dd>
 <dt>Sensor temperature</dt><dd id="temp">–</dd></dl>
 <p>Tilt and roll follow gravity and stay accurate. Turning the unit flat on the table (heading) is gyroscope-only and drifts slowly.</p>
 <p>The camera stream is paused while this page's server runs.</p></aside></main>
<script>
const $=id=>document.getElementById(id), cv=$('gl'), gl=cv.getContext('webgl2',{antialias:true});
const VS=`#version 300 es
layout(location=0) in vec3 aPos; layout(location=1) in vec3 aNorm;
uniform mat3 uModel; uniform mat4 uVP; uniform vec3 uScale,uOffset;
out vec3 vN;
void main(){ vec3 p=uModel*(aPos*uScale+uOffset); vN=uModel*aNorm; gl_Position=uVP*vec4(p,1.); }`;
const FS=`#version 300 es
precision mediump float; in vec3 vN; uniform vec3 uColor; out vec4 o;
void main(){ float l=0.45+0.55*max(dot(normalize(vN),normalize(vec3(0.4,-0.5,0.8))),0.); o=vec4(uColor*l,1.); }`;
function sh(t,s){const x=gl.createShader(t);gl.shaderSource(x,s);gl.compileShader(x);
 if(!gl.getShaderParameter(x,gl.COMPILE_STATUS))console.error(gl.getShaderInfoLog(x));return x}
const pr=gl.createProgram();gl.attachShader(pr,sh(gl.VERTEX_SHADER,VS));gl.attachShader(pr,sh(gl.FRAGMENT_SHADER,FS));gl.linkProgram(pr);gl.useProgram(pr);
const U=n=>gl.getUniformLocation(pr,n);
const faces=[[0,0,1],[0,0,-1],[1,0,0],[-1,0,0],[0,1,0],[0,-1,0]], cube=[];
for(const n of faces){const a=[n[1],n[2],n[0]], b=[n[1]*a[2]-n[2]*a[1],n[2]*a[0]-n[0]*a[2],n[0]*a[1]-n[1]*a[0]];
 for(const [s,t] of [[-1,-1],[1,-1],[1,1],[-1,-1],[1,1],[-1,1]])cube.push((n[0]+s*a[0]+t*b[0])/2,(n[1]+s*a[1]+t*b[1])/2,(n[2]+s*a[2]+t*b[2])/2,n[0],n[1],n[2]);}
gl.bindBuffer(gl.ARRAY_BUFFER,gl.createBuffer());gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(cube),gl.STATIC_DRAW);
gl.enableVertexAttribArray(0);gl.vertexAttribPointer(0,3,gl.FLOAT,false,24,0);
gl.enableVertexAttribArray(1);gl.vertexAttribPointer(1,3,gl.FLOAT,false,24,12);
gl.enable(gl.DEPTH_TEST);
const sub=(a,b)=>[a[0]-b[0],a[1]-b[1],a[2]-b[2]], cross=(a,b)=>[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]],
 norm=a=>{const l=Math.hypot(...a);return a.map(x=>x/l)}, dot=(a,b)=>a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
function viewProj(aspect){ // camera looking at the origin, world z up
 const eye=[0.42,-0.52,0.30], f=norm(sub([0,0,0],eye)), s=norm(cross(f,[0,0,1])), u=cross(s,f);
 const V=[s[0],u[0],-f[0],0, s[1],u[1],-f[1],0, s[2],u[2],-f[2],0, -dot(s,eye),-dot(u,eye),dot(f,eye),1];
 const t=1/Math.tan(0.35),n=0.05,fa=10, Pm=[t/aspect,0,0,0, 0,t,0,0, 0,0,(fa+n)/(n-fa),-1, 0,0,2*fa*n/(n-fa),0];
 const o=new Array(16).fill(0);for(let c=0;c<4;c++)for(let r=0;r<4;r++)for(let k=0;k<4;k++)o[c*4+r]+=Pm[k*4+r]*V[c*4+k];return o}
function qmat(q){const [w,x,y,z]=q;return [1-2*(y*y+z*z),2*(x*y+w*z),2*(x*z-w*y), 2*(x*y-w*z),1-2*(x*x+z*z),2*(y*z+w*x), 2*(x*z+w*y),2*(y*z-w*x),1-2*(x*x+y*y)]}
const qmul=(a,b)=>[a[0]*b[0]-a[1]*b[1]-a[2]*b[2]-a[3]*b[3],a[0]*b[1]+a[1]*b[0]+a[2]*b[3]-a[3]*b[2],a[0]*b[2]-a[1]*b[3]+a[2]*b[0]+a[3]*b[1],a[0]*b[3]+a[1]*b[2]-a[2]*b[1]+a[3]*b[0]];
let q=[1,0,0,0], target=[1,0,0,0], yaw0=0, front=-1;
const I=[1,0,0,0,1,0,0,0,1];
function box(model,scale,offset,color){gl.uniformMatrix3fv(U('uModel'),false,model);gl.uniform3fv(U('uScale'),scale);gl.uniform3fv(U('uOffset'),offset);gl.uniform3fv(U('uColor'),color);gl.drawArrays(gl.TRIANGLES,0,36)}
$('front').onclick=()=>front=-front;
$('zero').onclick=()=>{const [w,x,y,z]=target; yaw0=Math.atan2(2*(w*z+x*y),1-2*(y*y+z*z))};
function draw(){
 const w=cv.clientWidth*devicePixelRatio|0,h=cv.clientHeight*devicePixelRatio|0; if(cv.width!==w||cv.height!==h){cv.width=w;cv.height=h}
 gl.viewport(0,0,w,h);gl.clearColor(0.043,0.047,0.059,1);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
 gl.uniformMatrix4fv(U('uVP'),false,viewProj(w/h));
 // ease toward the newest reading
 let d=q[0]*target[0]+q[1]*target[1]+q[2]*target[2]+q[3]*target[3], s=d<0?-1:1;
 q=q.map((c,i)=>c+(s*target[i]-c)*0.5); const l=Math.hypot(...q); q=q.map(c=>c/l);
 const M=qmat(qmul([Math.cos(-yaw0/2),0,0,Math.sin(-yaw0/2)],q));
 for(let i=-4;i<=4;i++){box(I,[0.8,0.002,0.002],[0,i*0.1,-0.16],[0.2,0.21,0.25]);box(I,[0.002,0.8,0.002],[i*0.1,0,-0.16],[0.2,0.21,0.25])}
 box(M,[0.11,0.15,0.07],[0,0,0],[0.62,0.64,0.68]);                    // body
 box(M,[0.112,0.152,0.008],[0,0,0.036],[0.95,0.55,0.15]);              // top plate (orange)
 box(M,[0.012,0.05,0.04],[front*0.058,0.03,0.0],[0.06,0.06,0.08]);     // sensor window
 box(M,[0.012,0.022,0.022],[front*0.060,-0.045,0.0],[0.1,0.25,0.5]);   // lens
 box(M,[0.16,0.006,0.006],[0.135,0,0],[1,0.3,0.3]); box(M,[0.006,0.16,0.006],[0,0.155,0],[0.3,0.9,0.4]); box(M,[0.006,0.006,0.16],[0,0,0.115],[0.4,0.6,1]);
 requestAnimationFrame(draw)}
requestAnimationFrame(draw);
async function poll(){try{const s=await(await fetch('/pose')).json();
 if(s.q)target=s.q;
 const bad=s.stale||s.msg!=='live'; $('msg').textContent=bad?(s.msg==='live'?'no data from the kit':s.msg):'live'; $('msg').className=bad?'bad':'';
 $('tilt').textContent=s.tilt_deg===undefined?'–':s.tilt_deg.toFixed(1)+'°';
 $('acc').textContent=s.accel.map(v=>v.toFixed(2)).join('   '); $('gyr').textContent=s.gyro_dps.map(v=>v.toFixed(1)).join('   ');
 $('gu').textContent='— sensor unit '+s.gyro_unit; $('rate').textContent=s.rate_hz+' Hz'; $('temp').textContent=s.temp_c==null?'–':s.temp_c.toFixed(1)+' °C';
 }catch(e){$('msg').textContent='viewer stopped';$('msg').className='bad'} setTimeout(poll,16)}
poll();
</script></body></html>"""


def make_handler(fusion):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/":
                body, ctype = PAGE.encode(), "text/html; charset=utf-8"
            elif self.path.startswith("/pose"):
                body, ctype = json.dumps(fusion.state()).encode(), "application/json"
            else:
                self.send_error(404)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="192.168.2.2", help="kit IP or hostname")
    ap.add_argument("--port", type=int, default=8766, help="local web port")
    a = ap.parse_args()
    fusion = Fusion()
    kit = Kit(a.host, fusion)
    atexit.register(kit.cleanup)

    def _term(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _term)
    threading.Thread(target=kit.run, daemon=True).start()
    print(f"IMU viewer on http://127.0.0.1:{a.port}  (kit {a.host}) — Ctrl+C restores the camera stream", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(fusion)).serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
