#!/usr/bin/env python3
"""View a Gaussian splat (splats/*.ply, trained in the cloud from a recording) in the browser.

    python3 tools/view_splat.py [splats/XXXX.ply] [--port 8768]

With no file it shows the newest splat. Then open http://127.0.0.1:8768
Drag to look around, scroll to zoom, right-drag to pan, W A S D / Q E to walk. Needs internet for
three.js and the Spark splat renderer (the same one Renovue uses).
"""
import argparse
import glob
import json
import os
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Room splat</title>
<style>
 html,body{height:100%;margin:0;background:#0d0f12;color:#e8e8ea;font:14px/1.4 -apple-system,system-ui,sans-serif;overflow:hidden}
 header{position:fixed;top:0;left:0;right:0;padding:10px 16px;display:flex;gap:14px;align-items:center;flex-wrap:wrap;background:#0d0f12cc;z-index:2}
 h1{font-size:15px;margin:0} #info{color:#a8abb5} canvas{display:block}
 button{font:inherit;color:inherit;background:#23252c;border:1px solid #3a3d47;border-radius:6px;padding:4px 10px;cursor:pointer}
</style>
<script type="importmap">{"imports":{
 "three":"https://cdn.jsdelivr.net/npm/three@0.180.0/build/three.module.js",
 "three/addons/":"https://cdn.jsdelivr.net/npm/three@0.180.0/examples/jsm/",
 "@sparkjsdev/spark":"https://sparkjs.dev/releases/spark/2.3.0/spark.module.js"}}</script>
</head><body>
<header><h1>Room splat</h1><span id="info">loading…</span>
 <button id="play">Play the walk</button><input id="pos" type="range" min="0" max="0" value="0" style="width:260px" title="Views along the recorded walk: this is where the splat is trustworthy">
 <button id="turn">Turn upright</button><button id="reset">Reset view</button></header>
<script type="module">
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { SparkRenderer, SplatMesh } from "@sparkjsdev/spark";
const info = document.getElementById("info");
const renderer = new THREE.WebGLRenderer({ antialias: false });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene(), camera = new THREE.PerspectiveCamera(65, 1, 0.02, 500);
scene.add(new SparkRenderer({ renderer }));
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
const meta = await (await fetch("/meta.json")).json();
const bytes = new Uint8Array(await (await fetch("/splat.ply")).arrayBuffer());
const mesh = new SplatMesh({ fileBytes: bytes, fileName: "splat.ply" });
await mesh.initialized;
scene.add(mesh);
let turns = meta.turn || 0;
const place = () => mesh.rotation.set(turns * Math.PI / 2, 0, 0);
const home = () => { camera.position.set(...(meta.eye || [0, 0, 0.01])); controls.target.set(...(meta.look || [0, 0, -1])); controls.update(); };
const cams = meta.cams || [], pos = document.getElementById("pos"), play = document.getElementById("play");
let onPath = false, playing = false, at = 0;
const show = i => {                                  // stand exactly where the camera was for recorded view i
  onPath = true; at = i; pos.value = Math.round(i);
  const a = new THREE.Matrix4().fromArray(cams[Math.floor(i)]), b = new THREE.Matrix4().fromArray(cams[Math.min(cams.length - 1, Math.floor(i) + 1)]);
  const pa = new THREE.Vector3(), qa = new THREE.Quaternion(), pb = new THREE.Vector3(), qb = new THREE.Quaternion(), sc = new THREE.Vector3();
  a.decompose(pa, qa, sc); b.decompose(pb, qb, sc);
  const f = i - Math.floor(i);
  camera.position.copy(pa.lerp(pb, f)); camera.quaternion.copy(qa.slerp(qb, f));
  camera.fov = meta.fov || 51; camera.updateProjectionMatrix();
};
pos.max = Math.max(0, cams.length - 1);
pos.oninput = () => { playing = false; play.textContent = "Play the walk"; show(+pos.value); };
play.onclick = () => { playing = !playing; play.textContent = playing ? "Pause" : "Play the walk"; if (playing && at >= cams.length - 1) at = 0; };
controls.addEventListener("start", () => {            // dragging leaves the recorded path: orbit about a point 1 m ahead
  if (!onPath) return; onPath = playing = false; play.textContent = "Play the walk";
  const f = new THREE.Vector3(); camera.getWorldDirection(f); controls.target.copy(camera.position).addScaledVector(f, 1);
});
place(); home(); if (cams.length) show(0);
document.getElementById("turn").onclick = () => { turns = (turns + 1) % 4; place(); };
document.getElementById("reset").onclick = () => cams.length ? show(0) : home();
info.textContent = meta.name + " · " + (bytes.length / 1e6).toFixed(0) + " MB · drag to look, scroll to zoom, right-drag to pan, WASD/QE to walk";
const keys = {};
addEventListener("keydown", e => keys[e.key.toLowerCase()] = true);
addEventListener("keyup", e => keys[e.key.toLowerCase()] = false);
const fit = () => { renderer.setSize(innerWidth, innerHeight); camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); };
addEventListener("resize", fit); fit();
let last = performance.now();
renderer.setAnimationLoop(t => {
  const dt = Math.min(0.1, (t - last) / 1000); last = t;
  if (playing) { at = Math.min(cams.length - 1, at + dt * 12); show(at); if (at >= cams.length - 1) { playing = false; play.textContent = "Play the walk"; } }
  if (onPath) { renderer.render(scene, camera); return; }
  const f = new THREE.Vector3(); camera.getWorldDirection(f);
  const r = new THREE.Vector3().crossVectors(f, camera.up).normalize(), m = new THREE.Vector3();
  if (keys.w) m.add(f); if (keys.s) m.sub(f); if (keys.d) m.add(r); if (keys.a) m.sub(r);
  if (keys.e) m.add(camera.up); if (keys.q) m.sub(camera.up);
  if (m.lengthSq()) { m.normalize().multiplyScalar(dt * (meta.speed || 1)); camera.position.add(m); controls.target.add(m); }
  controls.update(); renderer.render(scene, camera);
});
</script></body></html>"""

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("splat", nargs="?", help="splat .ply (default: newest in ./splats)")
    ap.add_argument("--port", type=int, default=8768)
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = a.splat or max(glob.glob(os.path.join(here, "splats", "*.ply")), key=os.path.getmtime, default=None)
    if not path:
        raise SystemExit("no splat found in ./splats")
    side = path[:-4] + ".json"                       # optional: {"eye": [...], "look": [...], "turn": 0-3, "speed": m/s}
    meta = json.dumps(dict(json.load(open(side)) if os.path.exists(side) else {}, name=os.path.basename(path)))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            try:
                if self.path == "/splat.ply":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(os.path.getsize(path)))
                    self.end_headers()
                    with open(path, "rb") as f:
                        shutil.copyfileobj(f, self.wfile)
                    return
                body, ctype = (meta.encode(), "application/json") if self.path == "/meta.json" else (PAGE.encode(), "text/html; charset=utf-8")
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    print(f"Showing {os.path.basename(path)} on http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
