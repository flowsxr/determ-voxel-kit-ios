#!/usr/bin/env python3
"""View an assembled room (scene/scene.glb, made by build_scene.py) in the browser.

    python3 tools/view_scene.py [recordings/rec_XXXX] [--port 8769]

Then open http://127.0.0.1:8769 . Drag to orbit, scroll to zoom, right-drag to pan.
"Scan points" overlays the measured depth points, to check the models against reality.
Needs internet for three.js.
"""
import argparse
import glob
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Room scene</title>
<style>
 html,body{height:100%;margin:0;background:#e9ebee;color:#1c2026;font:14px/1.4 -apple-system,system-ui,sans-serif;overflow:hidden}
 header{position:fixed;top:0;left:0;right:0;padding:10px 16px;display:flex;gap:16px;align-items:center;flex-wrap:wrap;background:#e9ebeecc;z-index:2}
 h1{font-size:15px;margin:0} #info{color:#5a6270} canvas{display:block}
 button,label{font:inherit;color:inherit} button{background:#fff;border:1px solid #c3c8d0;border-radius:6px;padding:4px 10px;cursor:pointer}
</style>
<script type="importmap">{"imports":{
 "three":"https://cdn.jsdelivr.net/npm/three@0.180.0/build/three.module.js",
 "three/addons/":"https://cdn.jsdelivr.net/npm/three@0.180.0/examples/jsm/"}}</script>
</head><body>
<header><h1>Room scene</h1><span id="info">loading…</span>
 <label><input type="checkbox" id="dm" checked> scanned surface</label>
 <label><input type="checkbox" id="models" checked> object models</label>
 <label><input type="checkbox" id="shell" checked> flat walls and floor</label>
 <label><input type="checkbox" id="boxes"> boxes for objects without a model</label>
 <button id="top">Top view</button><button id="reset">Reset view</button></header>
<script type="module">
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
const $ = id => document.getElementById(id);
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene(); scene.background = new THREE.Color(0xe9ebee);
const camera = new THREE.PerspectiveCamera(50, 1, 0.05, 200);
const controls = new OrbitControls(camera, renderer.domElement); controls.enableDamping = true;
scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(3, 6, 2); scene.add(sun);
const gltf = await new GLTFLoader().loadAsync("/scene.glb");
scene.add(gltf.scene);
const box = new THREE.Box3().setFromObject(gltf.scene), c = box.getCenter(new THREE.Vector3()), r = box.getSize(new THREE.Vector3()).length() / 2;
const home = () => { camera.position.set(c.x + r * 0.9, c.y + r * 1.1, c.z + r * 0.9); controls.target.copy(c); controls.update(); };
home();
window.viewer = { camera, controls, look: (eye, target) => { camera.position.set(...eye); controls.target.set(...target); controls.update(); } };
$("reset").onclick = home;
$("top").onclick = () => { camera.position.set(c.x, c.y + r * 2.2, c.z + 0.001); controls.target.copy(c); controls.update(); };
const boxes = []; gltf.scene.traverse(o => { if (o.name && o.name.startsWith("box_")) boxes.push(o); });
$("boxes").onchange = () => boxes.forEach(b => b.visible = $("boxes").checked);
$("boxes").onchange();
const models = []; gltf.scene.traverse(o => { if (o.name && /^\d\d_/.test(o.name)) models.push(o); });
$("models").onchange = () => models.forEach(b => b.visible = $("models").checked);
const shell = []; gltf.scene.traverse(o => { if (o.name && (o.name === "floor" || o.name.startsWith("wall"))) shell.push(o); });
shell.forEach(g => g.traverse(o => { if (o.isMesh) o.material = new THREE.MeshBasicMaterial({ color: o.material.color }); }));   // unlit, like the scan
$("shell").onchange = () => shell.forEach(b => b.visible = $("shell").checked);
try {                                                   // the measured surface, with modelled objects cut out
  const dm = (await new GLTFLoader().loadAsync("/room_cut.glb")).scene;
  dm.traverse(o => { if (o.isMesh) { const map = o.material.map; if (map) map.anisotropy = 8; o.material = new THREE.MeshBasicMaterial({ map, side: THREE.FrontSide }); } });
  scene.add(dm); $("dm").onchange = () => dm.visible = $("dm").checked;
} catch (e) { $("dm").disabled = true; }
const meta = await (await fetch("/scene.json")).json();
$("info").textContent = `room ${meta.room.length_m} × ${meta.room.width_m} m, ceiling ${meta.room.ceiling_m} m · ${meta.placed.length} models placed · drag to orbit, scroll to zoom`;
const fit = () => { renderer.setSize(innerWidth, innerHeight); camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); };
addEventListener("resize", fit); fit();
renderer.setAnimationLoop(() => { controls.update(); renderer.render(scene, camera); });
</script></body></html>"""

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest with scene/)")
    ap.add_argument("--port", type=int, default=8769)
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec = a.rec or max((os.path.dirname(os.path.dirname(f)) for f in glob.glob(os.path.join(here, "recordings", "rec_*", "scene", "scene.glb"))),
                       key=os.path.getmtime, default=None)
    if not rec:
        raise SystemExit("no scene found; run build_scene.py first")
    files = {"/scene.glb": ("model/gltf-binary", "scene.glb"), "/room_cut.glb": ("model/gltf-binary", "room_cut.glb"), "/points.bin": ("application/octet-stream", "points.bin"),
             "/scene.json": ("application/json", "scene.json")}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            try:
                if self.path in files:
                    ctype, name = files[self.path]
                    body = open(os.path.join(rec, "scene", name), "rb").read()      # re-read: the scene may have been rebuilt
                else:
                    ctype, body = "text/html; charset=utf-8", PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    print(f"Showing {os.path.basename(rec)} on http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
