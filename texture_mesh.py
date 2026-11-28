#!/usr/bin/env python3
"""Paint the fused surface (recon/mesh.ply) with the colour stills, giving a photo-textured model of the room.

    .venv/bin/python texture_mesh.py [recordings/rec_XXXX] [--faces 400000] [--size 8192]

Every point of the surface is looked up in each sharp still that saw it (checked against that frame's own
depth image, so nothing is painted through an object in front), and the views are blended with a strong
preference for close, head-on, sharp ones. Writes <recording>/recon/room.glb: upright, floor at height 0,
in metres. View with: python3 view_room.py
"""
import argparse
import glob
import io
import json
import os
import time

import cv2
import numpy as np
import open3d as o3d
import torch
import trimesh
import xatlas
from PIL import Image

from reconstruct import Recording

T0 = time.time()


def log(msg):
    print(f"[{time.time() - T0:6.1f}s] {msg}", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest with recon/mesh.ply)")
    ap.add_argument("--faces", type=int, default=400000, help="triangles in the textured model")
    ap.add_argument("--size", type=int, default=8192, help="texture width and height in pixels")
    ap.add_argument("--min-sharp", type=float, default=80, help="ignore stills blurrier than this")
    a = ap.parse_args()
    here = os.path.dirname(os.path.abspath(__file__))
    rec = a.rec or max((os.path.dirname(os.path.dirname(f)) for f in glob.glob(os.path.join(here, "recordings", "rec_*", "recon", "mesh.ply"))),
                       key=os.path.getmtime, default=None)
    if not rec:
        raise SystemExit("no recon/mesh.ply found; run reconstruct.py first")
    dev = torch.device("mps" if torch.backends.mps.is_available() else "cpu")
    R = Recording(rec)
    z = np.load(os.path.join(rec, "recon", "poses.npz"))
    pose = dict(zip(z["ids"].tolist(), z["T"]))
    sharp = dict(zip(z["still_ids"].tolist(), z["sharp"].tolist()))
    cc = R.cal["color"]
    Kc, Dc, cw, ch = np.array(cc["K"]), cc["dist_opencv_k1k2p1p2k3k4k5k6"], cc["w"], cc["h"]
    Rdc, tdc = np.array(R.cal["depth_to_color"]["R"]), np.array(R.cal["depth_to_color"]["T_mm"]) / 1000.0

    # ---- lighter mesh + texture layout ----
    mesh = o3d.io.read_triangle_mesh(os.path.join(rec, "recon", "mesh.ply"))
    if len(mesh.triangles) > a.faces:
        mesh = mesh.simplify_quadric_decimation(a.faces)
    mesh.remove_degenerate_triangles()
    mesh.remove_unreferenced_vertices()
    mesh.compute_vertex_normals()
    V, F, VN = np.asarray(mesh.vertices), np.asarray(mesh.triangles), np.asarray(mesh.vertex_normals)
    log(f"mesh {len(F):,} triangles; laying out the texture (this is the slow part)")
    atlas = xatlas.Atlas()
    atlas.add_mesh(V.astype(np.float32), F.astype(np.uint32))
    po = xatlas.PackOptions()
    po.resolution, po.padding, po.bilinear, po.blockAlign = a.size, 2, True, False
    atlas.generate(xatlas.ChartOptions(), po)
    vmap, tris, uv = atlas[0]
    S = a.size
    log(f"layout done: {atlas.chart_count} charts, atlas {atlas.width}x{atlas.height}")
    P3, N3 = V[vmap].astype(np.float32), VN[vmap].astype(np.float32)
    px = uv * np.array([atlas.width, atlas.height]) * (S / max(atlas.width, atlas.height))      # texel coordinates

    # ---- which triangle owns each texel ----
    owner = np.full((S, S), -1, np.int32)
    tri_px = np.round((px[tris] - 0.5) * 16).astype(np.int32)          # sub-pixel precision; texel centres sit at +0.5
    for i in range(len(tris)):
        cv2.fillConvexPoly(owner, tri_px[i], int(i), lineType=cv2.LINE_8, shift=4)
    ty, tx = np.nonzero(owner >= 0)
    f = owner[ty, tx]
    A, B, C = px[tris[f, 0]], px[tris[f, 1]], px[tris[f, 2]]
    q = np.stack([tx + 0.5, ty + 0.5], 1)
    v0, v1, v2 = B - A, C - A, q - A
    den = v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1]
    den[np.abs(den) < 1e-9] = 1e-9
    b1 = np.clip((v2[:, 0] * v1[:, 1] - v1[:, 0] * v2[:, 1]) / den, 0, 1)
    b2 = np.clip((v0[:, 0] * v2[:, 1] - v2[:, 0] * v0[:, 1]) / den, 0, 1)
    b0 = np.clip(1 - b1 - b2, 0, 1)
    bs = (b0 + b1 + b2)[:, None]
    bary = np.stack([b0, b1, b2], 1) / bs
    pos = (P3[tris[f]] * bary[:, :, None]).sum(1).astype(np.float32)
    nrm = (N3[tris[f]] * bary[:, :, None]).sum(1)
    nrm = (nrm / np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-9)).astype(np.float32)
    area = mesh.get_surface_area()
    log(f"{len(pos):,} texels to paint, about {np.sqrt(area / len(pos)) * 1000:.1f} mm each")

    # ---- paint ----
    Pt, Nt = torch.from_numpy(pos).to(dev), torch.from_numpy(nrm).to(dev)
    acc = torch.zeros((len(pos), 3), device=dev)
    wsum = torch.zeros(len(pos), device=dev)
    k1, k2, p1, p2, k3, k4, k5, k6 = Dc
    stills = [i for i in sorted(sharp) if i in pose and sharp[i] >= a.min_sharp]
    CH = 3_000_000
    # Sort the texels into 25 cm cells so each still only has to consider the cells inside its view.
    cell = np.floor(pos / 0.25).astype(np.int64)
    cell -= cell.min(0)
    ckey = (cell[:, 0] * 4096 + cell[:, 1]) * 4096 + cell[:, 2]
    order = np.argsort(ckey, kind="stable")
    ukey, start, count = np.unique(ckey[order], return_index=True, return_counts=True)
    ccen = np.stack([np.add.reduceat(pos[order][:, k], start) / count for k in range(3)], 1)
    order_t = torch.from_numpy(order).to(dev)
    for n, i in enumerate(stills):
        T = pose[i]
        Rwd, twd = torch.tensor(T[:3, :3], dtype=torch.float32, device=dev), torch.tensor(T[:3, 3], dtype=torch.float32, device=dev)
        img = cv2.imread(os.path.join(rec, "color", "%06d.jpg" % i))
        img_t = torch.from_numpy(img[:, :, ::-1].copy()).to(dev).permute(2, 0, 1)[None].float()
        dep = torch.from_numpy(R.depth(i, zmax=6.0)).to(dev)
        Rdc_t, tdc_t = torch.tensor(Rdc, dtype=torch.float32, device=dev), torch.tensor(tdc, dtype=torch.float32, device=dev)
        quality = min(sharp[i], 300.0) / 300.0
        cd = (ccen - T[:3, 3]) @ T[:3, :3]                              # cell centres in the depth camera's axes
        near = (cd[:, 2] > -0.3) & (np.abs(cd[:, 0]) < 1.1 * cd[:, 2] + 0.5) & (np.abs(cd[:, 1]) < 1.1 * cd[:, 2] + 0.5) & (cd[:, 2] < 6.5)
        if not near.any():
            continue
        sel = torch.cat([order_t[a_:a_ + c_] for a_, c_ in zip(start[near], count[near])])
        for s0 in range(0, len(sel), CH):
            part = sel[s0:s0 + CH]
            P = Pt[part]
            Xd = (P - twd) @ Rwd                                        # into the depth camera's axes
            zd = Xd[:, 2]
            ud = torch.round(Xd[:, 0] / zd * R.K[0, 0] + R.K[0, 2]).long()
            vd = torch.round(Xd[:, 1] / zd * R.K[1, 1] + R.K[1, 2]).long()
            ok = (zd > 0.25) & (ud >= 0) & (ud < R.w) & (vd >= 0) & (vd < R.h)
            idx = torch.nonzero(ok)[:, 0]
            if len(idx) == 0:
                continue
            Xd, zd = Xd[idx], zd[idx]
            seen = dep[vd[idx], ud[idx]]
            vis = (seen > 0) & (torch.abs(seen - zd) < 0.025 + 0.01 * zd)     # this frame really saw this surface
            idx, Xd, zd = idx[vis], Xd[vis], zd[vis]
            Xc = Xd @ Rdc_t.T + tdc_t                                    # into the colour camera's axes
            x, y = Xc[:, 0] / Xc[:, 2], Xc[:, 1] / Xc[:, 2]
            r2 = x * x + y * y
            rad = (1 + k1 * r2 + k2 * r2 ** 2 + k3 * r2 ** 3) / (1 + k4 * r2 + k5 * r2 ** 2 + k6 * r2 ** 3)
            u = (x * rad + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)) * Kc[0, 0] + Kc[0, 2]
            v = (y * rad + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y) * Kc[1, 1] + Kc[1, 2]
            view = -Xd / torch.linalg.norm(Xd, dim=1, keepdim=True)     # surface -> camera, in depth camera axes
            facing = ((Nt[part[idx]] @ Rwd) * view).sum(1)
            edge = torch.minimum(torch.minimum(u, cw - 1 - u) / cw, torch.minimum(v, ch - 1 - v) / ch)
            ok = (Xc[:, 2] > 0.2) & (edge > 0.01) & (facing > 0.25)
            idx, u, v, facing, edge, zd = idx[ok], u[ok], v[ok], facing[ok], edge[ok], zd[ok]
            if len(idx) == 0:
                continue
            grid = torch.stack([u / (cw - 1) * 2 - 1, v / (ch - 1) * 2 - 1], 1)[None, None]
            col = torch.nn.functional.grid_sample(img_t, grid, mode="bilinear", align_corners=True)[0, :, 0].T
            w = (facing ** 2 / zd ** 2 * torch.clamp(edge * 12, max=1.0) * quality) ** 3      # strongly prefer the best views
            acc[part[idx]] += col * w[:, None]
            wsum[part[idx]] += w
        del sel, img_t, dep
        if dev.type == "mps":
            torch.mps.empty_cache()                                     # otherwise the graphics memory pool only grows
        if n % 50 == 0:
            log(f"still {n + 1}/{len(stills)}; {float((wsum > 0).float().mean()) * 100:.0f}% of the surface painted")
    painted = (wsum > 0).cpu().numpy()
    rgb = (acc / torch.clamp(wsum, min=1e-12)[:, None]).clamp(0, 255).cpu().numpy().astype(np.uint8)
    log(f"painted {painted.mean() * 100:.1f}% of the surface from {len(stills)} stills")

    tex = np.zeros((S, S, 3), np.float32)
    known = np.zeros((S, S), np.float32)
    tex[ty[painted], tx[painted]] = rgb[painted]
    known[ty[painted], tx[painted]] = 1
    for _ in range(8):                                                  # grow colours outward a few texels: hides seams between patches
        num, den_ = cv2.blur(tex * known[:, :, None], (3, 3)), cv2.blur(known, (3, 3))
        new = (known == 0) & (den_ > 0)
        tex[new] = num[new] / den_[new][:, None]
        known[new] = 1
    # Larger unseen areas take the average colour of that part of the surface, so they read as plain wall, not grey holes.
    lo_c, lo_k = tex * known[:, :, None], known.copy()
    for size in (S // 4, S // 16, S // 64, 8):
        c_s = cv2.resize(lo_c, (size, size), interpolation=cv2.INTER_AREA)
        k_s = cv2.resize(lo_k, (size, size), interpolation=cv2.INTER_AREA)
        fill = cv2.resize(c_s / np.maximum(k_s, 1e-6)[:, :, None], (S, S), interpolation=cv2.INTER_LINEAR)
        ok_s = cv2.resize((k_s > 0.02).astype(np.float32), (S, S), interpolation=cv2.INTER_NEAREST) > 0
        new = (known == 0) & ok_s
        tex[new] = fill[new]
        known[new] = 1
    tex = np.clip(tex, 0, 255).astype(np.uint8)
    tex = tex[::-1].copy()                                              # image rows run top-down, texture v runs bottom-up

    # ---- upright, floor at zero, walls square to the axes ----
    down = z["down"] / np.linalg.norm(z["down"])
    upv = -down
    a1 = np.cross(upv, [0.0, 0.0, 1.0])
    a1 /= np.linalg.norm(a1)
    W2S = np.stack([a1, upv, np.cross(a1, upv)])
    Vs, Ns = P3 @ W2S.T, N3 @ W2S.T
    flat = Vs[np.abs(Ns[:, 1]) < 0.2][:, [0, 2]]                        # wall points: find the turn that squares them up
    best = None
    for deg in np.arange(0, 90, 0.5):
        c, s_ = np.cos(np.radians(deg)), np.sin(np.radians(deg))
        t = flat @ np.array([[c, s_], [-s_, c]]).T
        sc = sum((np.histogram(t[:, k], np.arange(t[:, k].min(), t[:, k].max() + 0.03, 0.03))[0].astype(float) ** 2).sum() for k in (0, 1))
        if best is None or sc > best[0]:
            best = (sc, deg)
    c, s_ = np.cos(np.radians(best[1])), np.sin(np.radians(best[1]))
    Ry = np.array([[c, 0, s_], [0, 1, 0], [-s_, 0, c]])
    Vs = Vs @ Ry.T
    floor_pts = Vs[Ns[:, 1] > 0.9][:, 1]
    hist, edges = np.histogram(floor_pts, np.arange(floor_pts.min(), floor_pts.max() + 0.02, 0.02))
    floor = edges[np.argmax(hist[:max(1, len(hist) // 3)])] + 0.01     # the big level surface lowest down
    Vs[:, 1] -= floor
    world_to_room = np.eye(4)
    world_to_room[:3, :3] = Ry @ W2S
    world_to_room[1, 3] = -floor

    buf = io.BytesIO()
    Image.fromarray(tex).save(buf, "JPEG", quality=92)
    img = Image.open(io.BytesIO(buf.getvalue()))
    material = trimesh.visual.material.PBRMaterial(baseColorTexture=img, roughnessFactor=1.0, metallicFactor=0.0, doubleSided=False)
    tm = trimesh.Trimesh(vertices=Vs, faces=tris, visual=trimesh.visual.TextureVisuals(uv=uv, material=material), process=False)
    out = os.path.join(rec, "recon", "room.glb")
    tm.export(out)
    Image.fromarray(tex).resize((2048, 2048)).save(os.path.join(rec, "recon", "texture_preview.jpg"), quality=88)
    ext = Vs.max(0) - Vs.min(0)
    json.dump({"world_to_room": world_to_room.tolist(), "triangles": int(len(tris)), "texture_px": S, "texel_mm": float(np.sqrt(area / len(pos)) * 1000),
               "painted_pct": float(painted.mean() * 100), "stills_used": len(stills), "extent_m": ext.tolist()},
              open(os.path.join(rec, "recon", "room.json"), "w"), indent=1)
    log(f"wrote {out} ({os.path.getsize(out) / 1e6:.0f} MB): {len(tris):,} triangles, {ext[0]:.2f} x {ext[2]:.2f} m, height {ext[1]:.2f} m")
