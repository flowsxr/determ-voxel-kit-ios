"""THROWAWAY TEST, not product code: can the kit's own model be photo-textured, and how long does it take?

    <python> -m kit.spike.texture_spike /path/to/rec_YYYYMMDD_HHMMSS [--size 8192] [--out DIR]

Runs the kit's normal builder (kit.agent.mesh.build) into DIR, then paints the surface from the 4K stills the way
texture_mesh.py does on the Mac, and writes DIR/model.glb. Uses the graphics chip when torch can see one
(cuda on the kit, mps on the Mac). Needs, beyond the builder's own: torch, xatlas, opencv, trimesh.
"""
import argparse
import io
import json
import os
import time

import cv2
import numpy as np
import open3d as o3d
import torch
import trimesh
try:
    import xatlas
except ImportError:
    xatlas = None                      # not available on the kit: Open3D's own layout is used instead
from PIL import Image

from kit.agent.mesh import build as b
from kit.agent.mesh import geometry as g

T0 = time.time()
STAGES = []


def stage(name, t):
    STAGES.append((name, round(time.time() - t, 1)))
    print("[%6.1fs] %s: %.1f s" % (time.time() - T0, name, time.time() - t), flush=True)


def sharpness(path):
    """How crisp a still is: spread of its second differences, on a quarter-size grey copy."""
    im = Image.open(path)
    im.draft("L", (960, 540))
    a = np.asarray(im.convert("L"), np.float32)
    lap = a[1:-1, 1:-1] * 4 - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:]
    return float(lap.var())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("rec")
    ap.add_argument("--size", type=int, default=8192)
    ap.add_argument("--out")
    ap.add_argument("--all-stills", action="store_true", help="paint from every still the camera was followed for, not only the fused ones")
    ap.add_argument("--o3d-layout", action="store_true", help="use Open3D's texture layout even when xatlas is there")
    ap.add_argument("--partitions", type=int, default=6)
    ap.add_argument("--faces", type=int, default=150000, help="triangles in the textured model (the photo carries the detail)")
    a = ap.parse_args()
    out = a.out or os.path.join(a.rec, "mesh_tex")
    dev = torch.device("cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu")
    print("painting on:", dev, flush=True)
    if dev.type == "mps":
        torch.set_num_threads(1)       # on the Mac, torch and Open3D each bring their own thread library and can lock up

    # ---- 1. the kit's normal build, catching the surface before it is stood upright ----
    caught = {}
    real_upright, real_write = g.upright, g.write_mesh

    def upright(vertices, up):
        caught["world"] = np.array(vertices)
        return real_upright(vertices, up)

    def write_mesh(path, vertices, colours, triangles):
        caught["up"], caught["tri"] = np.array(vertices), np.array(triangles)
        return real_write(path, vertices, colours, triangles)

    g.upright, g.write_mesh = upright, write_mesh
    if a.all_stills:
        g.frames_to_fuse = lambda poses, ids, *k, **kw: list(ids)
    t = time.time()
    info = b.build(a.rec, out=out)
    stage("build (as today)", t)
    R = b.Recording(a.rec)
    z = np.load(os.path.join(out, "poses.npz"))
    pose = dict(zip(z["ids"].tolist(), z["T"]))

    # ---- 2. lighter mesh and texture layout ----
    t = time.time()
    mesh = o3d.geometry.TriangleMesh(o3d.utility.Vector3dVector(caught["world"]), o3d.utility.Vector3iVector(caught["tri"]))
    if len(mesh.triangles) > a.faces:
        mesh = mesh.simplify_quadric_decimation(a.faces)
    mesh.remove_degenerate_triangles()
    mesh.remove_unreferenced_vertices()
    mesh.compute_vertex_normals()
    V, F, VN = np.asarray(mesh.vertices), np.asarray(mesh.triangles), np.asarray(mesh.vertex_normals)
    stage("thin to %d triangles" % len(F), t)
    t = time.time()
    S = a.size
    if xatlas is not None and not a.o3d_layout:
        atlas = xatlas.Atlas()
        atlas.add_mesh(V.astype(np.float32), F.astype(np.uint32))
        po = xatlas.PackOptions()
        po.resolution, po.padding, po.bilinear, po.blockAlign = a.size, 2, True, False
        atlas.generate(xatlas.ChartOptions(), po)
        vmap, tris, uv = atlas[0]
        stage("texture layout, xatlas (%d patches)" % atlas.chart_count, t)
        px = uv * np.array([atlas.width, atlas.height]) * (S / max(atlas.width, atlas.height))
    else:
        tmesh = o3d.t.geometry.TriangleMesh.from_legacy(mesh)
        _, charts, _ = tmesh.compute_uvatlas(size=S, gutter=2.0, max_stretch=0.25, parallel_partitions=a.partitions)
        uv = tmesh.triangle.texture_uvs.numpy().reshape(-1, 2).astype(np.float32)     # three corners per triangle
        vmap, tris = F.reshape(-1), np.arange(len(F) * 3, dtype=np.uint32).reshape(-1, 3)
        stage("texture layout, Open3D (%d patches)" % charts, t)
        px = uv * S
    P3, N3 = V[vmap].astype(np.float32), VN[vmap].astype(np.float32)

    # ---- 3. which triangle owns each texel ----
    t = time.time()
    owner = np.full((S, S), -1, np.int32)
    tri_px = np.round((px[tris] - 0.5) * 16).astype(np.int32)
    for i in range(len(tris)):
        cv2.fillConvexPoly(owner, tri_px[i], int(i), lineType=cv2.LINE_8, shift=4)
    ty, tx = np.nonzero(owner >= 0)
    f = owner[ty, tx]
    del owner
    ty, tx = ty.astype(np.int32), tx.astype(np.int32)
    pos, nrm = np.empty((len(f), 3), np.float32), np.empty((len(f), 3), np.float32)
    for c0 in range(0, len(f), 4_000_000):                   # in pieces: all at once needs more memory than the kit has
        c = slice(c0, c0 + 4_000_000)
        tf = tris[f[c]]
        A, B, C = px[tf[:, 0]], px[tf[:, 1]], px[tf[:, 2]]
        q = np.stack([tx[c] + 0.5, ty[c] + 0.5], 1)
        v0, v1, v2 = B - A, C - A, q - A
        den = v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1]
        den[np.abs(den) < 1e-9] = 1e-9
        b1 = np.clip((v2[:, 0] * v1[:, 1] - v1[:, 0] * v2[:, 1]) / den, 0, 1)
        b2 = np.clip((v0[:, 0] * v2[:, 1] - v2[:, 0] * v0[:, 1]) / den, 0, 1)
        b0 = np.clip(1 - b1 - b2, 0, 1)
        bary = (np.stack([b0, b1, b2], 1) / (b0 + b1 + b2)[:, None]).astype(np.float32)
        pos[c] = (P3[tf] * bary[:, :, None]).sum(1)
        n_ = (N3[tf] * bary[:, :, None]).sum(1)
        nrm[c] = n_ / np.maximum(np.linalg.norm(n_, axis=1, keepdims=True), 1e-9)
    del A, B, C, q, v0, v1, v2, den, b0, b1, b2, bary, f, tf, n_
    texel_mm = float(np.sqrt(mesh.get_surface_area() / len(pos)) * 1000)
    stage("texel positions (%.1f M texels, %.1f mm each)" % (len(pos) / 1e6, texel_mm), t)

    # ---- 4. paint from the stills ----
    t = time.time()
    cc = R.cal["color"]
    Kc, Dc, cw, ch = np.array(cc["K"]), cc["dist_opencv_k1k2p1p2k3k4k5k6"], cc["w"], cc["h"]
    Rdc, tdc = np.array(R.cal["depth_to_color"]["R"]), np.array(R.cal["depth_to_color"]["T_mm"]) / 1000.0
    k1, k2, p1, p2, k3, k4, k5, k6 = Dc
    sharp = {i: sharpness(os.path.join(a.rec, "color", "%06d.jpg" % i)) for i in pose}
    top = float(np.percentile(list(sharp.values()), 90)) or 1.0
    stills = sorted(pose)
    stage("sharpness of %d stills" % len(stills), t)
    t = time.time()
    Pt, Nt = torch.from_numpy(pos), torch.from_numpy(nrm)          # kept in ordinary memory; pieces visit the graphics chip
    acc = torch.zeros((len(pos), 3))
    wsum = torch.zeros(len(pos))
    CH = 3_000_000
    lo = np.floor(pos.min(0) / 0.25)
    ckey = np.empty(len(pos), np.int64)
    for c0 in range(0, len(pos), 4_000_000):
        cell = (np.floor(pos[c0:c0 + 4_000_000] / 0.25) - lo).astype(np.int64)
        ckey[c0:c0 + 4_000_000] = (cell[:, 0] * 4096 + cell[:, 1]) * 4096 + cell[:, 2]
    order = np.argsort(ckey, kind="stable")
    ukey, start, count = np.unique(ckey[order], return_index=True, return_counts=True)
    ccen = np.stack([np.add.reduceat(pos[order, k], start) / count for k in range(3)], 1)
    order_t = torch.from_numpy(order)
    del cell, ckey, ukey
    Rdc_t, tdc_t = torch.tensor(Rdc, dtype=torch.float32, device=dev), torch.tensor(tdc, dtype=torch.float32, device=dev)
    for n, i in enumerate(stills):
        T = pose[i]
        Rwd, twd = torch.tensor(T[:3, :3], dtype=torch.float32, device=dev), torch.tensor(T[:3, 3], dtype=torch.float32, device=dev)
        img = np.asarray(Image.open(os.path.join(a.rec, "color", "%06d.jpg" % i)).convert("RGB"))
        img_t = torch.from_numpy(img.copy()).to(dev).permute(2, 0, 1)[None].float()
        dep = torch.from_numpy(R.depth(i, zmax=6.0)).to(dev)
        quality = min(sharp[i] / top, 1.0)
        cd = (ccen - T[:3, 3]) @ T[:3, :3]
        near = (cd[:, 2] > -0.3) & (np.abs(cd[:, 0]) < 1.1 * cd[:, 2] + 0.5) & (np.abs(cd[:, 1]) < 1.1 * cd[:, 2] + 0.5) & (cd[:, 2] < 6.5)
        if not near.any():
            continue
        sel = torch.cat([order_t[a_:a_ + c_] for a_, c_ in zip(start[near], count[near])])
        for s0 in range(0, len(sel), CH):
            part = sel[s0:s0 + CH]
            Nd = Nt[part].to(dev)
            Xd = (Pt[part].to(dev) - twd) @ Rwd
            zd = Xd[:, 2]
            ud = torch.round(Xd[:, 0] / zd * R.K[0, 0] + R.K[0, 2]).long()
            vd = torch.round(Xd[:, 1] / zd * R.K[1, 1] + R.K[1, 2]).long()
            ok = (zd > 0.25) & (ud >= 0) & (ud < R.w) & (vd >= 0) & (vd < R.h)
            idx = torch.nonzero(ok)[:, 0]
            if len(idx) == 0:
                continue
            Xd, zd = Xd[idx], zd[idx]
            seen = dep[vd[idx], ud[idx]]
            vis = (seen > 0) & (torch.abs(seen - zd) < 0.025 + 0.01 * zd)
            idx, Xd, zd = idx[vis], Xd[vis], zd[vis]
            Xc = Xd @ Rdc_t.T + tdc_t
            x, y = Xc[:, 0] / Xc[:, 2], Xc[:, 1] / Xc[:, 2]
            r2 = x * x + y * y
            rad = (1 + k1 * r2 + k2 * r2 ** 2 + k3 * r2 ** 3) / (1 + k4 * r2 + k5 * r2 ** 2 + k6 * r2 ** 3)
            u = (x * rad + 2 * p1 * x * y + p2 * (r2 + 2 * x * x)) * Kc[0, 0] + Kc[0, 2]
            v = (y * rad + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y) * Kc[1, 1] + Kc[1, 2]
            view = -Xd / torch.linalg.norm(Xd, dim=1, keepdim=True)
            facing = ((Nd[idx] @ Rwd) * view).sum(1)
            edge = torch.minimum(torch.minimum(u, cw - 1 - u) / cw, torch.minimum(v, ch - 1 - v) / ch)
            ok = (Xc[:, 2] > 0.2) & (edge > 0.01) & (facing > 0.25)
            idx, u, v, facing, edge, zd = idx[ok], u[ok], v[ok], facing[ok], edge[ok], zd[ok]
            if len(idx) == 0:
                continue
            grid = torch.stack([u / (cw - 1) * 2 - 1, v / (ch - 1) * 2 - 1], 1)[None, None]
            col = torch.nn.functional.grid_sample(img_t, grid, mode="bilinear", align_corners=True)[0, :, 0].T
            w = (facing ** 2 / zd ** 2 * torch.clamp(edge * 12, max=1.0) * quality) ** 3
            tgt = part[idx.cpu()]
            acc[tgt] += (col * w[:, None]).cpu()
            wsum[tgt] += w.cpu()
        del sel, img_t, dep
        if n % 25 == 0:
            print("[%6.1fs] still %d of %d" % (time.time() - T0, n + 1, len(stills)), flush=True)
        if dev.type == "mps":
            torch.mps.empty_cache()
    painted = (wsum > 0).numpy()
    rgb = (acc / torch.clamp(wsum, min=1e-12)[:, None]).clamp(0, 255).numpy().astype(np.uint8)
    stage("paint from %d stills (%.0f%% of the surface)" % (len(stills), painted.mean() * 100), t)

    del Pt, Nt, acc, wsum, order_t, order, pos, nrm          # make room for the full-size picture
    # ---- 5. fill what no still saw, save ----
    t = time.time()
    if dev.type == "cuda":
        torch.cuda.empty_cache()
    tex = np.zeros((S, S, 3), np.uint8)                      # one colour channel at a time, to fit the kit's memory
    known = np.zeros((S, S), np.float32)
    tex[ty[painted], tx[painted]] = rgb[painted]
    known[ty[painted], tx[painted]] = 1
    del rgb, ty, tx
    for _ in range(8):
        den_ = cv2.blur(known, (3, 3))
        new = (known == 0) & (den_ > 0)
        for c in range(3):
            num = cv2.blur(tex[:, :, c] * known, (3, 3))
            tex[:, :, c][new] = np.clip(num[new] / den_[new], 0, 255)
        known[new] = 1
    lo_k = known.copy()
    for size in (S // 4, S // 16, S // 64, 8):
        k_s = cv2.resize(lo_k, (size, size), interpolation=cv2.INTER_AREA)
        new = (known == 0) & (cv2.resize((k_s > 0.02).astype(np.float32), (S, S), interpolation=cv2.INTER_NEAREST) > 0)
        for c in range(3):
            c_s = cv2.resize(tex[:, :, c] * lo_k, (size, size), interpolation=cv2.INTER_AREA)
            fill = cv2.resize(c_s / np.maximum(k_s, 1e-6), (S, S), interpolation=cv2.INTER_LINEAR)
            tex[:, :, c][new] = np.clip(fill[new], 0, 255)
        known[new] = 1
    del known, lo_k, num, den_, fill, new
    tex = tex[::-1].copy()
    Vup, _ = real_upright(P3, z["up"])           # same turn as the builder; re-centred on this lighter mesh
    buf = io.BytesIO()
    Image.fromarray(tex).save(buf, "JPEG", quality=90)
    material = trimesh.visual.material.PBRMaterial(baseColorTexture=Image.open(io.BytesIO(buf.getvalue())), roughnessFactor=1.0,
                                                   metallicFactor=0.0, doubleSided=False)
    tm = trimesh.Trimesh(vertices=Vup, faces=tris, visual=trimesh.visual.TextureVisuals(uv=uv, material=material), process=False)
    glb = os.path.join(out, "model.glb")
    tm.export(glb)
    Image.fromarray(tex).resize((2048, 2048)).save(os.path.join(out, "texture_preview.jpg"), quality=88)
    stage("fill gaps and save", t)
    report = {"device": str(dev), "texture_px": S, "texel_mm": round(texel_mm, 2), "triangles": int(len(tris)),
              "painted_pct": round(float(painted.mean() * 100), 1), "stills": len(stills), "glb_mb": round(os.path.getsize(glb) / 1e6, 1),
              "untextured_mb": round(info["bytes"] / 1e6, 1), "stages_s": STAGES, "total_s": round(time.time() - T0, 1)}
    json.dump(report, open(os.path.join(out, "spike.json"), "w"), indent=1)
    print(json.dumps(report, indent=1))
