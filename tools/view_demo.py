#!/usr/bin/env python3
"""Editable room: move the furniture, change the floor and wall finish, read off the quantities.

    python3 tools/view_demo.py [recordings/rec_XXXX] [--port 8770]

Shows <recording>/demo/ (made by build_demo.py). Open http://127.0.0.1:8770 .
Drag empty space to orbit, scroll to zoom. Click a piece of furniture to select it, drag it to move it.
Needs internet for three.js.
"""
import argparse
import glob
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Editable room</title>
<style>
 :root{--bg:#eceef1;--panel:#ffffffee;--ink:#1c2026;--dim:#5d6572;--line:#d5d9e0;--accent:#1f6feb}
 html,body{height:100%;margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 -apple-system,system-ui,"Segoe UI",sans-serif;overflow:hidden}
 canvas{display:block;touch-action:none}
 #panel{position:fixed;top:12px;right:12px;width:290px;max-height:calc(100% - 24px);overflow:auto;background:var(--panel);border:1px solid var(--line);
   border-radius:12px;padding:14px 16px;box-sizing:border-box;backdrop-filter:blur(8px)}
 h1{font-size:16px;margin:0 0 2px} h2{font-size:11px;letter-spacing:.06em;text-transform:uppercase;color:var(--dim);margin:16px 0 6px;font-weight:600}
 #info{color:var(--dim);font-size:12.5px}
 table{border-collapse:collapse;width:100%} td{padding:2px 0;vertical-align:top} td:last-child{text-align:right;font-variant-numeric:tabular-nums;font-weight:600}
 .sw{display:flex;flex-wrap:wrap;gap:6px} .sw button{width:38px;height:38px;border-radius:8px;border:2px solid #fff;outline:1px solid var(--line);cursor:pointer;padding:0;background-size:cover}
 .sw button.on{outline:2px solid var(--accent)} .sw span{flex-basis:100%;font-size:12.5px;color:var(--dim)}
 .row{display:flex;gap:6px;flex-wrap:wrap} .row button,#bar button{font:inherit;color:inherit;background:#fff;border:1px solid var(--line);border-radius:7px;padding:5px 10px;cursor:pointer}
 .row button:disabled{opacity:.4;cursor:default}
 #bar{position:fixed;left:12px;top:12px;display:flex;gap:6px;flex-wrap:wrap;align-items:center;max-width:calc(100% - 330px)}
 #bar label{background:#fff;border:1px solid var(--line);border-radius:7px;padding:5px 10px;cursor:pointer}
 #hint{position:fixed;left:12px;bottom:12px;color:var(--dim);font-size:12.5px;background:#ffffffcc;padding:4px 10px;border-radius:7px}
 small{color:var(--dim)}
 @media (max-width:720px){#panel{top:auto;bottom:0;right:0;left:0;width:auto;max-height:45%;border-radius:12px 12px 0 0}#bar{max-width:100%}#hint{display:none}}
</style>
<script type="importmap">{"imports":{
 "three":"https://cdn.jsdelivr.net/npm/three@0.180.0/build/three.module.js",
 "three/addons/":"https://cdn.jsdelivr.net/npm/three@0.180.0/examples/jsm/"}}</script>
</head><body>
<div id="bar"><button id="reset">Reset layout</button><button id="top">Top view</button><button id="home">Room view</button>
 <label><input type="checkbox" id="filled" checked> filled-in surfaces</label></div>
<div id="panel">
 <h1>Editable room</h1><div id="info">loading…</div>
 <h2>Room</h2><table id="room"></table>
 <h2>Selected</h2><div id="sel"><small>Click a piece of furniture.</small></div>
 <div class="row" style="margin-top:6px"><button id="rl" disabled>⟲ Turn</button><button id="rr" disabled>⟳ Turn</button><button id="rm" disabled>Remove</button></div>
 <h2>Floor finish</h2><div class="sw" id="floors"><span id="floorname"></span></div>
 <h2>Wall paint</h2><div class="sw" id="walls"><span id="wallname"></span></div>
 <h2>Quantities</h2><table id="qty"></table>
 <small>Wall area is gross: doors and windows are not deducted.</small>
</div>
<div id="hint">Drag empty space to orbit · scroll to zoom · click furniture to select, drag to move</div>
<script type="module">
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
const $ = id => document.getElementById(id);
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;
document.body.appendChild(renderer.domElement);
const scene = new THREE.Scene(); scene.background = new THREE.Color(0xeceef1);
const camera = new THREE.PerspectiveCamera(55, 1, 0.05, 100);
const controls = new OrbitControls(camera, renderer.domElement); controls.enableDamping = true; controls.maxPolarAngle = Math.PI * 0.495;
scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1.7));
const sun = new THREE.DirectionalLight(0xffffff, 1.3); sun.position.set(2, 6, 3); scene.add(sun);

const meta = await (await fetch("/demo.json")).json();
const R = meta.rect, W = R.x1 - R.x0, D = R.z1 - R.z0, H = meta.ceiling_m, cx = (R.x0 + R.x1) / 2, cz = (R.z0 + R.z1) / 2;
const loader = new GLTFLoader(), texLoader = new THREE.TextureLoader();
const img = src => new Promise((ok, bad) => { const i = new Image(); i.onload = () => ok(i); i.onerror = bad; i.src = src; });

// ---- the scanned surface, split into its parts ----
const gltf = await loader.loadAsync("/room.glb");
let src; gltf.scene.traverse(o => { if (o.isMesh) src = o; });
const baseMap = src.material.map; baseMap.anisotropy = 8;
const scanMat = new THREE.MeshBasicMaterial({ map: baseMap, side: THREE.FrontSide });
const index = src.geometry.index.array;
const pieces = {}, fixed = [], rawFloor = [], filled = [], wallQuads = [];
let floorQuad;
function partMesh(p) {
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", src.geometry.attributes.position); g.setAttribute("uv", src.geometry.attributes.uv);
  g.setIndex(new THREE.BufferAttribute(index.subarray(p.start * 3, (p.start + p.count) * 3), 1));
  g.boundingSphere = new THREE.Sphere(new THREE.Vector3(cx, H / 2, cz), 20);
  return new THREE.Mesh(g, scanMat);
}
for (const p of meta.parts) {
  const m = partMesh(p);
  if (p.kind === "furniture") {
    const pivot = new THREE.Vector3((p.lo[0] + p.hi[0]) / 2, 0, (p.lo[2] + p.hi[2]) / 2);
    const g = new THREE.Group(); g.position.copy(pivot); m.position.copy(pivot).negate(); g.add(m);
    g.userData = { name: p.name, pivot, home: pivot.clone(), size: [p.hi[0] - p.lo[0], p.hi[1], p.hi[2] - p.lo[2]] };
    pieces[p.name] = g; scene.add(g);
  } else { scene.add(m); (p.kind === "floor" ? rawFloor : fixed).push(m); }
}
// ---- generated 3D models ride on the piece they stand on ----
if (meta.models.length) {
  const mg = await loader.loadAsync("/models.glb");
  for (const d of meta.models) {
    const node = mg.scene.getObjectByName(d.id); if (!node) continue;
    const host = pieces[d.host];
    if (host) { const wrap = new THREE.Group(); wrap.position.copy(host.userData.pivot).negate(); wrap.add(node); host.add(wrap);
      host.userData.size[1] = Math.max(host.userData.size[1], d.hi[1]); }
    else scene.add(node);
  }
}
// ---- filled-in flat surfaces: whole floor, continuous walls, solid furniture bodies ----
function quadMesh(q, tex) {
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(q.corners.flat(), 3));
  g.setAttribute("uv", new THREE.Float32BufferAttribute([0, 0, 1, 0, 1, 1, 0, 1], 2));
  g.setIndex([0, 1, 2, 0, 2, 3]);
  return new THREE.Mesh(g, new THREE.MeshBasicMaterial({ map: tex, side: q.kind === "body" ? THREE.DoubleSide : THREE.FrontSide }));
}
for (const q of meta.quads) {
  const tex = await texLoader.loadAsync("/" + q.image); tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = 8;
  const m = quadMesh(q, tex); m.userData.q = q; filled.push(m);
  const host = pieces[q.host];
  if (host) { m.position.copy(host.userData.pivot).negate(); host.add(m); } else scene.add(m);
  if (q.kind === "wall") wallQuads.push(m);
  if (q.kind === "floor") floorQuad = m;
}
for (const b of meta.solids || []) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(b.hi[0] - b.lo[0], b.hi[1] - b.lo[1], b.hi[2] - b.lo[2]),
    new THREE.MeshLambertMaterial({ color: new THREE.Color(`rgb(${b.rgb})`) }));
  const host = pieces[b.host], c = new THREE.Vector3((b.lo[0] + b.hi[0]) / 2, (b.lo[1] + b.hi[1]) / 2, (b.lo[2] + b.hi[2]) / 2);
  m.position.copy(host ? c.sub(host.userData.pivot) : c); (host || scene).add(m); m.userData.q = { host: b.host }; filled.push(m);
}
// ---- soft contact shadow under every piece ----
const sc = document.createElement("canvas"); sc.width = sc.height = 128;
{ const c = sc.getContext("2d"), g = c.createRadialGradient(64, 64, 8, 64, 64, 64); g.addColorStop(0, "rgba(0,0,0,.42)"); g.addColorStop(.6, "rgba(0,0,0,.22)"); g.addColorStop(1, "rgba(0,0,0,0)"); c.fillStyle = g; c.fillRect(0, 0, 128, 128); }
const shadowTex = new THREE.CanvasTexture(sc);
for (const g of Object.values(pieces)) {
  const s = new THREE.Mesh(new THREE.PlaneGeometry(g.userData.size[0] * 1.35, g.userData.size[2] * 1.35),
    new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, depthWrite: false }));
  s.rotation.x = -Math.PI / 2; s.position.y = 0.006; s.renderOrder = 1; g.add(s); g.userData.shadow = s;
}

// ---- finishes ----
function planks(base, dark, opts = {}) {            // a 2 m x 2 m patch of flooring drawn on a canvas
  const c = document.createElement("canvas"); c.width = c.height = 1024; const x = c.getContext("2d");
  let seed = opts.seed || 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  if (opts.tile) {
    const n = opts.tile, s = 1024 / n; x.fillStyle = dark; x.fillRect(0, 0, 1024, 1024);
    for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) { const v = 0.94 + rnd() * 0.1; x.fillStyle = base; x.globalAlpha = v; x.fillRect(i * s + 2, j * s + 2, s - 4, s - 4); }
    x.globalAlpha = 1;
  } else if (opts.plain) {
    x.fillStyle = base; x.fillRect(0, 0, 1024, 1024);
    for (let i = 0; i < 2600; i++) { x.fillStyle = rnd() > .5 ? "rgba(255,255,255,.035)" : "rgba(0,0,0,.035)"; const r = 4 + rnd() * 34; x.beginPath(); x.arc(rnd() * 1024, rnd() * 1024, r, 0, 7); x.fill(); }
  } else {
    const rows = 14, h = 1024 / rows;
    for (let r = 0; r < rows; r++) { let px = -rnd() * 500;
      while (px < 1024) { const w = 380 + rnd() * 330; x.fillStyle = base; x.fillRect(px, r * h, w, h);
        x.fillStyle = `rgba(${rnd() > .5 ? "255,255,255" : "0,0,0"},${(0.03 + rnd() * 0.1).toFixed(3)})`; x.fillRect(px, r * h, w, h);
        for (let k = 0; k < 9; k++) { x.strokeStyle = `rgba(0,0,0,${(0.03 + rnd() * 0.05).toFixed(3)})`; x.lineWidth = 1; const y = r * h + rnd() * h; x.beginPath(); x.moveTo(px, y); x.bezierCurveTo(px + w * .3, y + (rnd() - .5) * 8, px + w * .6, y + (rnd() - .5) * 8, px + w, y); x.stroke(); }
        x.fillStyle = dark; x.fillRect(px + w - 1.5, r * h, 1.5, h); px += w; }
      x.fillStyle = dark; x.fillRect(0, r * h, 1024, 1.5); }
  }
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set((W + .12) / 2, (D + .12) / 2); t.anisotropy = 8;
  return { tex: t, swatch: c.toDataURL("image/jpeg", .6) };
}
const realFloor = floorQuad ? floorQuad.material.map : null;
const FLOORS = [["As scanned", null], ["Light oak", planks("#c9a877", "#8e6f47")], ["Walnut", planks("#6f4a30", "#3d2516", { seed: 11 })],
  ["Grey tile, 60 cm", planks("#b9bcc0", "#8d9197", { tile: 3.4 })], ["Polished concrete", planks("#a3a39e", "#000", { plain: 1 })]];
const WALLS = [["As scanned", null], ["Warm white", "#f1ece1"], ["Sage", "#a9b89e"], ["Sky", "#a8c4d8"], ["Terracotta", "#c98463"], ["Charcoal", "#4a4f57"]];
let floorPick = 0, wallPick = 0;

// wall paint: recolour only the plain-wall pixels of the scan, and keep the light and shadow that was really there
const baseImg = baseMap.image, TW = baseImg.width, TH = baseImg.height;
const work = document.createElement("canvas"); work.width = TW; work.height = TH;
const wctx = work.getContext("2d", { willReadFrequently: true });
wctx.drawImage(baseImg, 0, 0); const orig = wctx.getImageData(0, 0, TW, TH);
const mc = document.createElement("canvas"); mc.width = TW; mc.height = TH; const mctx = mc.getContext("2d", { willReadFrequently: true });
mctx.drawImage(await img("/wallmask.png"), 0, 0, TW, TH); const mask = mctx.getImageData(0, 0, TW, TH).data;
let refY = 0, nref = 0; for (let i = 0; i < mask.length; i += 64) if (mask[i] > 127) { refY += 0.299 * orig.data[i] + 0.587 * orig.data[i + 1] + 0.114 * orig.data[i + 2]; nref++; }
refY = nref ? refY / nref : 150;
const paintedTex = new THREE.CanvasTexture(work); paintedTex.flipY = false; paintedTex.colorSpace = THREE.SRGBColorSpace; paintedTex.anisotropy = 8;
const wallOrig = wallQuads.map(m => { const i = m.material.map.image, c = document.createElement("canvas"); c.width = i.width; c.height = i.height;
  const x = c.getContext("2d", { willReadFrequently: true }); x.drawImage(i, 0, 0); return { m, c, x, data: x.getImageData(0, 0, c.width, c.height), tex: m.material.map }; });
function shade(o, d, i, rgb, ref) {
  const y = 0.299 * o[i] + 0.587 * o[i + 1] + 0.114 * o[i + 2], f = Math.min(1.3, Math.max(0.3, Math.pow(y / ref, 0.85)));
  d[i] = Math.min(255, rgb[0] * f); d[i + 1] = Math.min(255, rgb[1] * f); d[i + 2] = Math.min(255, rgb[2] * f);
}
function paintWalls(hex) {
  if (!hex) { scanMat.map = baseMap; wallOrig.forEach(w => w.m.material.map = w.tex); return; }
  const rgb = [1, 3, 5].map(k => parseInt(hex.slice(k, k + 2), 16));
  const out = new ImageData(new Uint8ClampedArray(orig.data), TW, TH), d = out.data, o = orig.data;
  for (let i = 0; i < d.length; i += 4) if (mask[i] > 127) shade(o, d, i, rgb, refY);
  wctx.putImageData(out, 0, 0); paintedTex.needsUpdate = true; scanMat.map = paintedTex;
  for (const w of wallOrig) {
    const od = w.data.data, nd = new ImageData(new Uint8ClampedArray(od), w.c.width, w.c.height);
    for (let i = 0; i < od.length; i += 4) shade(od, nd.data, i, rgb, refY);
    w.x.putImageData(nd, 0, 0);
    if (!w.ctex) { w.ctex = new THREE.CanvasTexture(w.c); w.ctex.colorSpace = THREE.SRGBColorSpace; }
    w.ctex.needsUpdate = true; w.m.material.map = w.ctex;
  }
}
function setFloor(k) { floorPick = k; if (floorQuad) floorQuad.material.map = FLOORS[k][1] ? FLOORS[k][1].tex : realFloor; refresh(); }
function setWall(k) { wallPick = k; paintWalls(WALLS[k][1]); refresh(); }
FLOORS.forEach(([name, f], k) => { const b = document.createElement("button"); b.title = name; b.style.backgroundImage = `url(${f ? f.swatch : "/floor_real.jpg"})`; b.onclick = () => setFloor(k); $("floors").insertBefore(b, $("floorname")); });
WALLS.forEach(([name, hex], k) => { const b = document.createElement("button"); b.title = name; b.style.background = hex || `rgb(${meta.wall_rgb})`; b.onclick = () => setWall(k); $("walls").insertBefore(b, $("wallname")); });

// ---- measurements and quantities ----
const M = meta.measure, f1 = v => v.toFixed(1), f2 = v => v.toFixed(2);
$("room").innerHTML = `<tr><td>Length × width</td><td>${f2(M.length_m)} × ${f2(M.width_m)} m</td></tr><tr><td>Ceiling height</td><td>${f2(H)} m</td></tr>
 <tr><td>Floor area</td><td>${f1(M.floor_m2)} m²</td></tr><tr><td>Wall area</td><td>${f1(M.wall_m2)} m²</td></tr><tr><td>Volume</td><td>${f1(M.volume_m3)} m³</td></tr>`;
function refresh() {
  [...$("floors").querySelectorAll("button")].forEach((b, k) => b.classList.toggle("on", k === floorPick));
  [...$("walls").querySelectorAll("button")].forEach((b, k) => b.classList.toggle("on", k === wallPick));
  $("floorname").textContent = FLOORS[floorPick][0]; $("wallname").textContent = WALLS[wallPick][0];
  const rows = [];
  if (floorPick) rows.push([`${FLOORS[floorPick][0]} flooring <small>(+10% cutting waste)</small>`, f1(M.floor_m2 * 1.1) + " m²"], ["Skirting board", f1(M.perimeter_m) + " m"]);
  if (wallPick) rows.push([`${WALLS[wallPick][0]} paint <small>(2 coats, 10 m² per litre)</small>`, f1(M.wall_m2 * 2 / 10) + " L"]);
  $("qty").innerHTML = rows.length ? rows.map(r => `<tr><td>${r[0]}</td><td>${r[1]}</td></tr>`).join("") : `<tr><td><small>Pick a floor finish or wall paint.</small></td><td></td></tr>`;
}
// ---- select, move, turn, remove ----
let selected = null, drag = null;
const helper = new THREE.Box3Helper(new THREE.Box3(), 0x1f6feb); helper.visible = false; scene.add(helper);
const ray = new THREE.Raycaster(), ptr = new THREE.Vector2();
const setPtr = e => { const r = renderer.domElement.getBoundingClientRect(); ptr.set((e.clientX - r.left) / r.width * 2 - 1, -(e.clientY - r.top) / r.height * 2 + 1); ray.setFromCamera(ptr, camera); };
const ownerOf = o => { while (o && !(o.userData && o.userData.pivot)) o = o.parent; return o; };
function select(g) {
  selected = g; helper.visible = !!g; ["rl", "rr", "rm"].forEach(id => $(id).disabled = !g);
  if (!g) { $("sel").innerHTML = "<small>Click a piece of furniture.</small>"; return; }
  const s = g.userData.size;
  $("sel").innerHTML = `<table><tr><td style="text-transform:capitalize">${g.userData.name}</td><td>${f2(s[0])} × ${f2(s[2])} m</td></tr><tr><td>Height</td><td>${f2(s[1])} m</td></tr></table>`;
}
function boxOf(g) {                              // the piece's own box, turned and moved with it
  const s = g.userData.size, c = Math.abs(Math.cos(g.rotation.y)), n = Math.abs(Math.sin(g.rotation.y));
  const hx = (s[0] * c + s[2] * n) / 2, hz = (s[0] * n + s[2] * c) / 2;
  return new THREE.Box3(new THREE.Vector3(g.position.x - hx, 0, g.position.z - hz), new THREE.Vector3(g.position.x + hx, s[1], g.position.z + hz));
}
function clampInRoom(g) {
  const b = boxOf(g), p = g.position;
  if (b.min.x < R.x0) p.x += R.x0 - b.min.x; if (b.max.x > R.x1) p.x -= b.max.x - R.x1;
  if (b.min.z < R.z0) p.z += R.z0 - b.min.z; if (b.max.z > R.z1) p.z -= b.max.z - R.z1;
}
const visiblePieces = () => Object.values(pieces).filter(g => g.visible);
renderer.domElement.addEventListener("pointerdown", e => {
  if (e.button !== 0) return; setPtr(e);
  const all = ray.intersectObjects([...visiblePieces(), ...fixed, ...filled.filter(m => m.visible && !m.userData.q.host)], true).filter(h => h.object !== h.object.parent?.userData?.shadow);
  const g = all.length ? ownerOf(all[0].object) : null;
  if (!g) { select(null); return; }
  select(g); controls.enabled = false;
  const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -all[0].point.y);
  drag = { g, plane, off: g.position.clone().sub(all[0].point) }; renderer.domElement.setPointerCapture(e.pointerId);
});
renderer.domElement.addEventListener("pointermove", e => {
  if (!drag) return; setPtr(e); const hit = new THREE.Vector3();
  if (ray.ray.intersectPlane(drag.plane, hit)) { drag.g.position.x = hit.x + drag.off.x; drag.g.position.z = hit.z + drag.off.z; clampInRoom(drag.g); }
});
addEventListener("pointerup", () => { drag = null; controls.enabled = true; });
const turn = a => { if (selected) { selected.rotation.y += a; clampInRoom(selected); } };
$("rl").onclick = () => turn(Math.PI / 12); $("rr").onclick = () => turn(-Math.PI / 12);
$("rm").onclick = () => { if (selected) { selected.visible = false; select(null); } };
$("reset").onclick = () => { for (const g of Object.values(pieces)) { g.position.copy(g.userData.home); g.rotation.y = 0; g.visible = true; } select(null); };
addEventListener("keydown", e => { if (e.key === "Delete" || e.key === "Backspace") $("rm").onclick(); if (e.key === "q") turn(Math.PI / 12); if (e.key === "e") turn(-Math.PI / 12); if (e.key === "Escape") select(null); });
$("filled").onchange = () => { const on = $("filled").checked; filled.forEach(m => m.visible = on); rawFloor.forEach(m => m.visible = !on); Object.values(pieces).forEach(g => g.userData.shadow.visible = on); };
$("filled").onchange();

// ---- camera ----
const look = (eye, target) => { camera.position.set(...eye); controls.target.set(...target); controls.update(); };
const homeView = () => look([R.x1 - 0.25, H * 0.93, R.z1 - 0.25], [cx - W * 0.22, 0.55, cz - D * 0.2]);
$("home").onclick = homeView; $("top").onclick = () => look([cx, Math.max(W, D) * 1.75, cz + 0.001], [cx, 0, cz]);
homeView();
window.viewer = { look, pieces, select, setFloor, setWall, camera, controls };
const fit = () => { renderer.setSize(innerWidth, innerHeight); camera.aspect = innerWidth / innerHeight; camera.updateProjectionMatrix(); };
addEventListener("resize", fit); fit(); refresh();
$("info").textContent = `${Object.keys(pieces).length} movable pieces · ${meta.models.length} object models`;
renderer.setAnimationLoop(() => { controls.update(); if (selected) helper.box.copy(boxOf(selected)); renderer.render(scene, camera); });
</script></body></html>"""

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest with demo/)")
    ap.add_argument("--port", type=int, default=8770)
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec = a.rec or max((os.path.dirname(os.path.dirname(f)) for f in glob.glob(os.path.join(here, "recordings", "rec_*", "demo", "demo.json"))),
                       key=os.path.getmtime, default=None)
    if not rec:
        raise SystemExit("no demo found; run build_demo.py first")
    root = os.path.join(rec, "demo")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            try:
                name = os.path.basename(self.path.split("?")[0])
                path = os.path.join(root, name)
                if name and os.path.isfile(path):
                    ctype = "model/gltf-binary" if name.endswith(".glb") else mimetypes.guess_type(name)[0] or "application/octet-stream"
                    body = open(path, "rb").read()
                else:
                    ctype, body = "text/html; charset=utf-8", PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    print(f"Showing {os.path.basename(rec)} on http://127.0.0.1:{a.port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), Handler).serve_forever()
