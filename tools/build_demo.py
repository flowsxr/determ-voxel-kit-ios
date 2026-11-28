#!/usr/bin/env python3
"""Turn a textured room scan into an editable room: furniture you can move, walls and floor you can refinish.

    .venv/bin/python tools/build_demo.py [recordings/rec_XXXX]

Needs <recording>/recon/room.glb (reconstruct.py + texture_mesh.py) and <recording>/objects/ (find_objects.py).
The scanned surface is split into: the floor, the walls, each free-standing piece of furniture (with whatever
sits on it), and the rest of the room (fixed). Wall pixels that are plain wall, not posters, doors or windows,
are marked so the viewer can repaint them and keep the real light and shadow.
Writes <recording>/demo/: room.glb (one mesh, triangles ordered by part), wallmask.png (which texture pixels
are repaintable wall), demo.json (parts, room rectangle, measurements). View with: python3 tools/view_demo.py
"""
import argparse
import glob
import json
import os

import cv2
import numpy as np
import trimesh
from scipy import ndimage
from scipy.spatial import cKDTree

ANCHORS = {"bed", "sofa", "couch", "desk", "table", "dining table", "nightstand", "wardrobe", "cabinet", "drawer unit",
           "bookshelf"}
SEATS = {"office chair", "chair", "stool", "armchair"}
NOT_WALL = {"door", "mirror", "window", "curtain", "poster", "picture", "television", "whiteboard"}


def clusters(points, voxel):
    """Label points by connected occupied cells of a voxel grid. Returns one label per point (1..n)."""
    g = np.floor((points - points.min(0)) / voxel).astype(int) + 1
    occ = np.zeros(g.max(0) + 2, bool)
    occ[g[:, 0], g[:, 1], g[:, 2]] = True
    lab, _ = ndimage.label(occ, structure=np.ones((3, 3, 3)))
    return lab[g[:, 0], g[:, 1], g[:, 2]]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest with recon/room.glb)")
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec = a.rec or max((os.path.dirname(os.path.dirname(f)) for f in glob.glob(os.path.join(here, "recordings", "rec_*", "recon", "room.glb"))),
                       key=os.path.getmtime, default=None)
    if not rec:
        raise SystemExit("no recording with recon/room.glb; run reconstruct.py and texture_mesh.py first")
    scan = trimesh.load(os.path.join(rec, "recon", "room.glb"), force="mesh", process=False)
    M = np.array(json.load(open(os.path.join(rec, "recon", "room.json")))["world_to_room"])
    objs = json.load(open(os.path.join(rec, "objects", "objects.json")))["objects"]
    img = np.asarray(scan.visual.material.baseColorTexture.convert("RGB"))
    TH, TW = img.shape[:2]

    # ---- square the room up: turn it so the walls run along x and z ----
    V = np.asarray(scan.vertices, np.float64)
    vn = np.asarray(scan.vertex_normals)
    flat = V[(np.abs(vn[:, 1]) < 0.2) & (V[:, 1] > 0.3) & (V[:, 1] < 2.5)][:, [0, 2]]
    best = None
    for deg in np.arange(-45, 45, 0.25):
        c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
        t = flat @ np.array([[c, s], [-s, c]]).T
        sc = sum((np.histogram(t[:, k], np.arange(t[:, k].min(), t[:, k].max() + 0.02, 0.02))[0].astype(float) ** 2).sum() for k in (0, 1))
        if best is None or sc > best[0]:
            best = (sc, deg)
    c, s = np.cos(np.radians(best[1])), np.sin(np.radians(best[1]))
    Ry = np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
    V = V @ Ry.T
    frame = np.eye(4)
    frame[:3, :3], frame[:3, 3] = Ry @ M[:3, :3], Ry @ M[:3, 3]
    F = np.asarray(scan.faces)
    tri = V[F]
    fc = tri.mean(1)
    fn = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    fa = np.linalg.norm(fn, axis=1) / 2
    fn /= np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-12)
    print(f"squared up by {best[1]:.2f} deg; {len(F):,} triangles, {fa.sum():.1f} m2")

    # ---- the room rectangle: the outermost strong wall on each side ----
    mid = V[(V[:, 1] > 0.3) & (V[:, 1] < 2.5)]
    lim = []
    for k in (0, 2):
        e = np.arange(mid[:, k].min() - 0.02, mid[:, k].max() + 0.06, 0.04)
        h = np.histogram(mid[:, k], e)[0].astype(float)
        strong = np.where(h > 0.2 * h.max())[0]
        lim.append((float(e[strong[0]] + 0.02), float(e[strong[-1]] + 0.02)))
    (x0, x1), (z0, z1) = lim
    ceil_h = float(np.percentile(V[:, 1], 99.7))
    print(f"room {x1 - x0:.2f} x {z1 - z0:.2f} m, ceiling {ceil_h:.2f} m")
    inside = (fc[:, 0] > x0 - 0.15) & (fc[:, 0] < x1 + 0.15) & (fc[:, 2] > z0 - 0.15) & (fc[:, 2] < z1 + 0.15)

    # ---- floor, wall planes, ceiling ----
    floor = inside & (fc[:, 1] < 0.2) & (fn[:, 1] > 0.7)
    plane_of = np.full(len(F), -1)
    planes = []
    for ax in (0, 2):
        m = inside & (np.abs(fn[:, ax]) > 0.85) & ~floor
        e = np.arange(fc[m, ax].min() - 0.01, fc[m, ax].max() + 0.03, 0.02)
        hs = np.convolve(np.histogram(fc[m, ax], e, weights=fa[m])[0], np.ones(3), "same")
        for i in np.argsort(-hs):
            if hs[i] < 0.8:
                break
            cpos = float(e[i] + 0.01)
            if any(p["axis"] == ax and abs(cpos - p["at"]) < 0.09 for p in planes):
                continue
            mm = m & (np.abs(fc[:, ax] - cpos) < 0.05) & (plane_of < 0)
            ys = fc[mm, 1]
            if len(ys) and np.percentile(ys, 97) - np.percentile(ys, 3) > 1.2:
                loose_fit = inside & ~floor & (np.abs(fn[:, ax]) > 0.7) & (np.abs(fc[:, ax] - cpos) < 0.08) & (plane_of < 0)   # walls bow a little
                plane_of[loose_fit] = len(planes)
                planes.append({"axis": ax, "at": cpos, "area_m2": round(float(fa[mm].sum()), 2)})
    wall = plane_of >= 0
    ceil = inside & (fc[:, 1] > ceil_h - 0.25) & ~wall
    print(f"floor seen {fa[floor].sum():.1f} m2, walls seen {fa[wall].sum():.1f} m2 on {len(planes)} planes, ceiling seen {fa[ceil].sum():.1f} m2")

    # ---- what the detector found, in this frame ----
    Q = {o["id"]: np.load(os.path.join(rec, "objects", "points", o["id"] + ".npy")).astype(np.float64) @ frame[:3, :3].T + frame[:3, 3]
         for o in objs}
    label = {o["id"]: o["label"] for o in objs}

    # ---- furniture: seats come from the detector, everything else from its top surface ----
    free = inside & ~floor & ~wall & ~ceil & (fc[:, 1] < 1.75)
    part = np.full(len(F), -1)                                       # -1 fixed room, >= 0 a movable piece
    seeds = []
    for oid, pts in Q.items():
        if label[oid] in SEATS and len(pts) > 100:
            near = free & (cKDTree(pts).query(fc, distance_upper_bound=0.06)[0] < 0.06)
            if fa[near].sum() > 0.1:
                part[near] = len(seeds)
                seeds.append({"label": label[oid], "faces": near})
    tops = np.where(free & (part < 0) & (fn[:, 1] > 0.6) & (fc[:, 1] > 0.25) & (fc[:, 1] < 1.3))[0]
    tl = clusters(fc[tops], 0.05)
    tarea = np.bincount(tl, weights=fa[tops])
    for cidx in np.argsort(-tarea):
        if tarea[cidx] < 0.15:
            break
        f = tops[tl == cidx]
        votes = {}
        for oid, pts in Q.items():                                    # name it after the furniture label found on it
            if label[oid] in ANCHORS:
                d = cKDTree(pts).query(fc[f], distance_upper_bound=0.08)[0]
                votes[label[oid]] = votes.get(label[oid], 0) + float(fa[f][d < 0.08].sum())
        name = max(votes, key=votes.get) if votes and max(votes.values()) > 0.02 else None
        if name is None:
            hmed = float(np.median(fc[f, 1]))
            name = "table" if 0.6 < hmed < 1.0 else "furniture"
        mask = np.zeros(len(F), bool)
        mask[f] = True
        part[f] = len(seeds)
        seeds.append({"label": name, "faces": mask})
    # grow each seed over the untagged surface touching it, staying within its own footprint
    box = []
    for sd in seeds:
        p = fc[sd["faces"]]
        lo, hi = np.percentile(p, 2, 0), np.percentile(p, 98, 0)
        box.append((lo - [0.15, 9, 0.15], hi + [0.15, 0.8, 0.15]))
    cand = np.where(free)[0]
    for _ in range(60):
        known, unknown = cand[part[cand] >= 0], cand[part[cand] < 0]
        if not len(known) or not len(unknown):
            break
        d, j = cKDTree(fc[known]).query(fc[unknown], distance_upper_bound=0.10)
        ok = np.isfinite(d)
        got = part[known[j[ok]]]
        u = unknown[ok]
        lo, hi = np.array([box[g][0] for g in got]), np.array([box[g][1] for g in got])
        fits = ((fc[u] >= lo) & (fc[u] <= hi)).all(1)
        if not fits.any():
            break
        part[u[fits]] = got[fits]
    # drop crumbs: bits of a piece not joined to its main body
    for k in range(len(seeds)):
        f = np.where(part == k)[0]
        cl = clusters(fc[f], 0.08)
        ar = np.bincount(cl, weights=fa[f])
        part[f[ar[cl] < 0.25 * ar.max()]] = -1

    # ---- generated 3D models (placed by build_scene.py) replace the scan of those objects ----
    keep = inside.copy()
    loose = np.where(free & (part < 0))[0]                            # stray slivers floating in the room, away from every wall
    if len(loose):
        cl = clusters(fc[loose], 0.06)
        ar = np.bincount(cl, weights=fa[loose])
        cmin = np.stack([np.minimum.reduceat(v_[np.argsort(cl)], np.r_[0, np.cumsum(np.bincount(cl))[:-1]][np.bincount(cl) > 0]) for v_ in
                         (fc[loose, 0] - x0, x1 - fc[loose, 0], fc[loose, 2] - z0, z1 - fc[loose, 2])]).min(0)
        ids = np.where(np.bincount(cl) > 0)[0]
        stray = ids[(ar[ids] < 0.4) & (cmin > 0.3)]
        keep[loose[np.isin(cl, stray)]] = False
    out = os.path.join(rec, "demo")
    os.makedirs(out, exist_ok=True)
    models, mscene = [], trimesh.Scene()
    sj = os.path.join(rec, "scene", "scene.json")
    R4 = np.eye(4)
    R4[:3, :3] = Ry
    for pl in (json.load(open(sj))["placed"] if os.path.exists(sj) else []):
        path = os.path.join(rec, "objects", "models", pl["model"])
        if not os.path.exists(path) or pl["id"] not in Q:
            continue
        m = trimesh.load(path, force="mesh")
        m.apply_translation(-(m.bounds[0] + m.bounds[1]) / 2)
        Mo = np.eye(4)
        th = np.radians(pl["turn_deg"])
        Mo[:3, :3] = np.array([[np.cos(th), 0, np.sin(th)], [0, 1, 0], [-np.sin(th), 0, np.cos(th)]]) * pl["scale"]
        Mo[:3, 3] = pl["position"]
        m.apply_transform(R4 @ Mo)
        cut = keep & (cKDTree(Q[pl["id"]]).query(fc, distance_upper_bound=0.05)[0] < 0.05)
        owners = part[cut & (part >= 0)]
        cen = (m.bounds[0] + m.bounds[1]) / 2
        if len(owners) and fa[cut & (part >= 0)].sum() > 0.2 * fa[cut].sum():
            host = int(np.bincount(owners).argmax())
        else:
            host = next((k for k, (lo, hi) in enumerate(box) if (cen >= lo).all() and (cen <= hi).all()), -1)
        keep &= ~cut
        mscene.add_geometry(m, node_name=pl["id"])
        models.append({"id": pl["id"], "label": pl["label"], "host": host, "lo": m.bounds[0].round(3).tolist(), "hi": m.bounds[1].round(3).tolist()})
    if models:
        mscene.export(os.path.join(out, "models.glb"))

    # ---- order the triangles by part and write one mesh ----
    group = np.where(floor, 1, 0)                                    # 0 fixed, 1 scanned floor, 2+ furniture
    group[part >= 0] = part[part >= 0] + 2
    order = np.argsort(group[keep], kind="stable")
    kept = np.where(keep)[0][order]
    parts, names, part_name = [], {}, {}
    g_sorted = group[kept]
    for g in np.unique(g_sorted):
        idx = np.where(g_sorted == g)[0]
        f = kept[idx]
        entry = {"start": int(idx[0]), "count": int(len(idx))}
        if g == 0:
            entry.update(name="room", kind="fixed")
        elif g == 1:
            entry.update(name="floor", kind="floor")
        else:
            lab = seeds[g - 2]["label"]
            names[lab] = names.get(lab, 0) + 1
            pts = V[F[f]].reshape(-1, 3)
            lo, hi = np.percentile(pts, 1, 0), np.percentile(pts, 99, 0)
            entry.update(name=lab if names[lab] == 1 else f"{lab} {names[lab]}", kind="furniture", lo=[round(float(v), 3) for v in lo],
                         hi=[round(float(v), 3) for v in hi], area_m2=round(float(fa[f].sum()), 2))
            part_name[g - 2] = entry["name"]
            print(f'  {entry["name"]:<14} {hi[0] - lo[0]:.2f} x {hi[2] - lo[2]:.2f} m, {hi[1]:.2f} m high, {entry["area_m2"]} m2 of surface')
        parts.append(entry)
    for m in models:
        m["host"] = part_name.get(m["host"])
    uv = np.asarray(scan.visual.uv)
    mesh = trimesh.Trimesh(vertices=V, faces=F[kept], visual=trimesh.visual.TextureVisuals(uv=uv, material=scan.visual.material), process=False)
    mesh.remove_unreferenced_vertices()
    mesh.export(os.path.join(out, "room.glb"))

    # ---- every texture pixel: which triangle it belongs to and where it is in the room ----
    px = np.stack([uv[:, 0] * TW, (1 - uv[:, 1]) * TH], 1)
    owner = np.full((TH, TW), -1, np.int32)
    tri_px = np.round((px[F[kept]] - 0.5) * 16).astype(np.int32)
    for i in range(len(kept)):
        cv2.fillConvexPoly(owner, tri_px[i], int(i), lineType=cv2.LINE_8, shift=4)
    ty, tx = np.nonzero(owner >= 0)
    f = kept[owner[ty, tx]]
    A, B, C = px[F[f, 0]], px[F[f, 1]], px[F[f, 2]]
    q = np.stack([tx + 0.5, ty + 0.5], 1)
    v0, v1, v2 = B - A, C - A, q - A
    den = v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1]
    den[np.abs(den) < 1e-9] = 1e-9
    b1 = np.clip((v2[:, 0] * v1[:, 1] - v1[:, 0] * v2[:, 1]) / den, 0, 1)
    b2 = np.clip((v0[:, 0] * v2[:, 1] - v2[:, 0] * v0[:, 1]) / den, 0, 1)
    b0 = np.clip(1 - b1 - b2, 0, 1)
    pos = ((V[F[f, 0]] * b0[:, None] + V[F[f, 1]] * b1[:, None] + V[F[f, 2]] * b2[:, None]) / (b0 + b1 + b2)[:, None]).astype(np.float32)
    del A, B, C, q, v0, v1, v2, den, b0, b1, b2
    rgb = img[ty, tx]
    t_wall, t_plane, t_part, t_floor, t_n = wall[f] & (part[f] < 0), plane_of[f], part[f], floor[f], fn[f].astype(np.float32)

    def ortho(sel, ucoord, vcoord, u0, v0_, nu, nv, cell):
        """Average colour of the chosen texture pixels on a flat grid (row 0 = low v). Returns image, seen-mask."""
        gu, gv = np.floor((ucoord - u0) / cell).astype(int), np.floor((vcoord - v0_) / cell).astype(int)
        ok = (gu >= 0) & (gu < nu) & (gv >= 0) & (gv < nv)
        k = gv[ok] * nu + gu[ok]
        n = np.bincount(k, minlength=nu * nv).astype(np.float32)
        im = np.stack([np.bincount(k, weights=rgb[sel][ok][:, ch], minlength=nu * nv) for ch in range(3)], 1) / np.maximum(n, 1)[:, None]
        return im.reshape(nv, nu, 3).astype(np.float32), n.reshape(nv, nu) > 0

    def fill(im, seen, soften=0.0, default=(128, 128, 128)):
        """Fill the unseen cells from their seen surroundings, nearest first."""
        o, w = im * seen[:, :, None], seen.astype(np.float32)
        done = seen.copy()
        for sg in (1.5, 3, 6, 12, 24, 48, 96, 192):
            num, den_ = cv2.GaussianBlur(im * w[:, :, None], (0, 0), sg), cv2.GaussianBlur(w, (0, 0), sg)
            new = ~done & (den_ > 0.02)
            o[new] = num[new] / den_[new][:, None]
            done |= new
        o[~done] = default
        if soften:
            sm = cv2.GaussianBlur(o, (0, 0), soften)
            o = np.where(seen[:, :, None], o, sm)
        return o

    quads = []

    def add_quad(name, origin, u, v, normal, image, kind, host=None):
        """A flat rectangle origin + s*u + t*v showing `image` (rows from low v), facing `normal`."""
        origin, u, v = np.array(origin, float), np.array(u, float), np.array(v, float)
        pic = image[::-1]
        if np.cross(u, v) @ np.array(normal, float) < 0:
            origin, u, pic = origin + u, -u, pic[:, ::-1]
        fn_ = f"{name}.jpg"
        cv2.imwrite(os.path.join(out, fn_), cv2.cvtColor(np.clip(pic, 0, 255).astype(np.uint8), cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 90])
        quads.append({"name": name, "kind": kind, "host": host, "image": fn_,
                      "corners": [[round(float(c), 4) for c in p] for p in (origin, origin + u, origin + u + v, origin + v)]})

    # ---- which wall pixels are plain, repaintable wall ----
    lab_img = cv2.cvtColor(img, cv2.COLOR_RGB2LAB).astype(np.float32)
    Lb = cv2.GaussianBlur(lab_img[:, :, 0], (0, 0), 1.2)
    grad = np.hypot(cv2.Sobel(Lb, cv2.CV_32F, 1, 0), cv2.Sobel(Lb, cv2.CV_32F, 0, 1))
    wmask = np.zeros((TH, TW), np.uint8)
    wmask[ty[t_wall], tx[t_wall]] = 1
    solid = cv2.erode(wmask, np.ones((7, 7), np.uint8)) > 0          # away from chart edges, where the gradient is false
    wi = np.where(t_wall)[0]
    tl_lab, tl_grad, tl_solid, wpos = lab_img[ty[wi], tx[wi]], grad[ty[wi], tx[wi]], solid[ty[wi], tx[wi]], pos[wi]
    calm = tl_solid & (tl_grad < np.percentile(tl_grad[tl_solid], 60))
    bright = np.percentile(tl_lab[calm, 0], 75)                       # the painted wall is the big bright plain surface, not blinds or doors
    tone = np.median(tl_lab[calm & (np.abs(tl_lab[:, 0] - bright) < 15)], 0)
    notwall = [p for oid, p in Q.items() if label[oid] in NOT_WALL]
    blocked = cKDTree(np.concatenate(notwall)).query(wpos, distance_upper_bound=0.08)[0] < 0.08 if notwall else np.zeros(len(wi), bool)
    paint = np.zeros(len(wi), bool)
    CELL = 0.015
    for pi, p in enumerate(planes):
        sel = np.where(t_plane[wi] == pi)[0]
        if not len(sel):
            continue
        other = 2 if p["axis"] == 0 else 0
        gu = np.floor((wpos[sel, other] - wpos[sel, other].min()) / CELL).astype(int)
        gv = np.floor((wpos[sel, 1] - wpos[sel, 1].min()) / CELL).astype(int)
        shp = (gv.max() + 1, gu.max() + 1)
        n = np.bincount(gv * shp[1] + gu, minlength=shp[0] * shp[1]).reshape(shp).astype(np.float32)

        def cellmean(values, weight=None):
            wgt = np.ones(len(sel), np.float32) if weight is None else weight.astype(np.float32)
            num = np.bincount(gv * shp[1] + gu, weights=values * wgt, minlength=shp[0] * shp[1]).reshape(shp)
            den_ = np.bincount(gv * shp[1] + gu, weights=wgt, minlength=shp[0] * shp[1]).reshape(shp)
            return num / np.maximum(den_, 1e-6), den_ > 0
        busy, has = cellmean(tl_grad[sel], tl_solid[sel])
        Lc, ac, bc = cellmean(tl_lab[sel, 0])[0], cellmean(tl_lab[sel, 1])[0], cellmean(tl_lab[sel, 2])[0]
        blk = cellmean(blocked[sel].astype(np.float32))[0]
        Llocal = cv2.blur(np.where(n > 0, Lc, 0), (41, 41)) / np.maximum(cv2.blur((n > 0).astype(np.float32), (41, 41)), 1e-3)
        thing = (n > 0) & ((has & (busy > 20)) | (np.abs(ac - tone[1]) > 14) | (np.abs(bc - tone[2]) > 22) | (Lc < Llocal - 50) | (Lc < tone[0] - 70) | (blk > 0.3))
        thing = cv2.morphologyEx(thing.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        thing = cv2.morphologyEx(thing, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))
        ncc, cc, stats, _ = cv2.connectedComponentsWithStats(thing)
        small = np.isin(cc, np.where(stats[:, cv2.CC_STAT_AREA] < 120)[0])       # under about 16 cm across: a smudge, not a poster
        thing[small] = 0
        thing = cv2.dilate(thing, np.ones((3, 3), np.uint8)) > 0
        paint[sel] = ~thing[gv, gu]
        p["paintable_m2"] = round(float((~thing & (n > 0)).sum() * CELL * CELL), 2)
    maskimg = np.zeros((TH, TW), np.uint8)
    maskimg[ty[wi], tx[wi]] = np.where(paint, 255, 0)
    edge = (owner < 0) & (cv2.dilate((owner >= 0).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)   # seam pixels around each chart
    maskimg[edge] = cv2.dilate(maskimg, np.ones((3, 3), np.uint8))[edge]
    cv2.imwrite(os.path.join(out, "wallmask.png"), maskimg)
    ref_l = float(np.median(tl_lab[paint, 0])) if paint.any() else float(tone[0])
    tone_rgb = [int(v) for v in cv2.cvtColor(np.uint8([[tone]]), cv2.COLOR_LAB2RGB)[0, 0]]
    print(f"repaintable wall: {paint.mean() * 100:.0f}% of the wall pixels")

    # ---- continuous walls: a smooth wall behind every scanned wall, in the colours measured next to each gap ----
    WC = 0.02
    pw = wi[paint]                                                    # plain-wall pixels only: posters and shadows of things stay out
    mid_room = np.array([(x0 + x1) / 2, 0, (z0 + z1) / 2])
    for key, ax, at in (("x0", 0, x0), ("x1", 0, x1), ("z0", 2, z0), ("z1", 2, z1)):
        other = 2 if ax == 0 else 0
        o0, o1 = (z0, z1) if ax == 0 else (x0, x1)
        sel = pw[np.abs(pos[pw, ax] - at) < 0.30]
        nu, nv = int(np.ceil((o1 - o0 + 0.1) / WC)), int(np.ceil(ceil_h / WC))
        im, seen = ortho(sel, pos[sel, other], pos[sel, 1], o0 - 0.05, 0, nu, nv, WC)
        im = cv2.GaussianBlur(fill(im, seen, soften=4, default=tone_rgb), (0, 0), 7)
        outward = 1.0 if at > mid_room[ax] else -1.0
        origin, u = np.zeros(3), np.zeros(3)
        origin[ax], origin[other] = at + outward * 0.06, o0 - 0.05
        u[other] = nu * WC
        nrm = np.zeros(3)
        nrm[ax] = -outward
        add_quad("wall_" + key, origin, u, [0, nv * WC, 0], nrm, cv2.resize(im, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC), "wall")
    for pi, p in enumerate(planes):                                   # inner wall faces (a step or recess in the wall)
        ax, at = p["axis"], p["at"]
        side0, side1 = (x0, x1) if ax == 0 else (z0, z1)
        if min(abs(at - side0), abs(at - side1)) < 0.12:
            continue
        other = 2 if ax == 0 else 0
        sel_all = wi[t_plane[wi] == pi]
        sel = pw[t_plane[pw] == pi]
        if len(sel) < 5000:
            continue
        a0, a1 = np.percentile(pos[sel_all, other], [1, 99])
        nu, nv = int(np.ceil((a1 - a0) / WC)), int(np.ceil(ceil_h / WC))
        im, seen = ortho(sel, pos[sel, other], pos[sel, 1], a0, 0, nu, nv, WC)
        im = cv2.GaussianBlur(fill(im, seen, soften=4, default=tone_rgb), (0, 0), 7)
        outward = 1.0 if at > mid_room[ax] else -1.0
        origin, u = np.zeros(3), np.zeros(3)
        origin[ax], origin[other] = at + outward * 0.06, a0
        u[other] = nu * WC
        nrm = np.zeros(3)
        nrm[ax] = -outward
        add_quad(f"wall_step{pi}", origin, u, [0, nv * WC, 0], nrm, cv2.resize(im, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC), "wall")

    # ---- the floor: the real floor material, laid across the whole room ----
    FC = 0.004
    fsel = np.where(t_floor)[0]
    nu, nv = int(np.ceil((x1 - x0) / FC)), int(np.ceil((z1 - z0) / FC))
    fim, fseen = ortho(fsel, pos[fsel, 0], pos[fsel, 2], x0, z0, nu, nv, FC)
    flab = cv2.cvtColor(np.clip(fim, 0, 255).astype(np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
    ftone = np.median(flab[fseen], 0) if fseen.any() else np.array([150, 128, 135], np.float32)
    clean = fseen & (np.abs(flab - ftone).max(2) < 28)                # floor-coloured cells only: no slippers, paper or cables
    clean = cv2.morphologyEx(clean.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    clean = cv2.erode(clean, np.ones((9, 9), np.uint8)) > 0
    hgt, bestr = np.zeros(nu, int), (0, 0, 0, 0, 0)                   # largest clean rectangle (histogram method)
    for r in range(nv):
        hgt = np.where(clean[r], hgt + 1, 0)
        stack = []
        for cidx in range(nu + 1):
            cur = hgt[cidx] if cidx < nu else 0
            start = cidx
            while stack and stack[-1][1] >= cur:
                s_, h_ = stack.pop()
                score = min(h_, 400) * min(cidx - s_, 400)               # a patch about 1.6 m across is plenty
                if score > bestr[0]:
                    bestr = (score, r - h_ + 1, s_, h_, cidx - s_)
                start = s_
            stack.append((start, cur))
    _, r0, c0, rh, cw = bestr
    rh, cw = min(rh, 400), min(cw, 400)
    floor_quality = "sampled"
    if rh * cw * FC * FC < 0.04:                                      # too little clean floor seen: fall back to its colour
        tile = np.tile(cv2.cvtColor(np.uint8([[ftone]]), cv2.COLOR_LAB2RGB).astype(np.float32), (64, 64, 1))
        floor_quality = "plain colour"
    else:
        tile = fill(fim[r0:r0 + rh, c0:c0 + cw], fseen[r0:r0 + rh, c0:c0 + cw])
        low = cv2.GaussianBlur(tile, (0, 0), min(rh, cw) / 3.0)       # take the room's uneven light out of the sample
        tile = tile / np.maximum(low, 1) * np.median(tile.reshape(-1, 3), 0)
    for axis in (0, 1):                                               # cross-fade opposite edges so the sample repeats without a seam
        n_ = tile.shape[axis]
        b = max(2, n_ // 6)
        t_ = np.moveaxis(tile, axis, 0)
        ramp = np.linspace(0, 1, b, dtype=np.float32)[:, None, None]
        head_ = t_[:b] * ramp + t_[n_ - b:] * (1 - ramp)
        tile = np.moveaxis(np.concatenate([head_, t_[b:n_ - b]], 0), 0, axis)
    reps = (int(np.ceil(nv / tile.shape[0])), int(np.ceil(nu / tile.shape[1])))
    floor_tex = np.tile(tile, (reps[0], reps[1], 1))[:nv, :nu]
    add_quad("floor_real", [x0 - 0.06, 0.0, z0 - 0.06], [x1 - x0 + 0.12, 0, 0], [0, 0, z1 - z0 + 0.12], [0, 1, 0], floor_tex[::2, ::2], "floor")
    print(f"floor: {floor_quality}, sample {cw * FC:.2f} x {rh * FC:.2f} m of {fseen.sum() * FC * FC:.1f} m2 seen")

    # ---- solid bodies: close each boxy piece (bed, cabinet...) with its own colours so it has no holes ----
    BOXY = {"bed", "sofa", "couch", "cabinet", "wardrobe", "nightstand", "drawer unit", "furniture"}
    BC = 0.006
    for k, nm in part_name.items():
        if seeds[k]["label"] not in BOXY:
            continue
        sel = np.where(t_part == k)[0]
        if len(sel) < 20000:
            continue
        P, N = pos[sel], t_n[sel]
        lo, hi = np.percentile(P, 1.5, 0), np.percentile(P, 98.5, 0)
        up = N[:, 1] > 0.6
        top = float(np.percentile(P[up, 1], 12)) - 0.02 if up.sum() > 1000 else float(hi[1]) - 0.05
        lo, hi = lo + [0.03, 0, 0.03], hi - [0.03, 0, 0.03]
        body = np.median(rgb[sel], 0)
        nu_, nv_ = int(np.ceil((hi[0] - lo[0]) / BC)), int(np.ceil((hi[2] - lo[2]) / BC))
        im, seen = ortho(sel[up], P[up, 0], P[up, 2], lo[0], lo[2], nu_, nv_, BC)
        add_quad(f"{nm.replace(' ', '_')}_top", [lo[0], top, lo[2]], [hi[0] - lo[0], 0, 0], [0, 0, hi[2] - lo[2]], [0, 1, 0],
                 fill(im, seen, soften=2, default=body), "body", nm)
        for tag, ax, sgn in (("xa", 0, -1), ("xb", 0, 1), ("za", 2, -1), ("zb", 2, 1)):
            other = 2 if ax == 0 else 0
            facing = (N[:, ax] * sgn > 0.5) & (P[:, 1] < top + 0.05)
            nu_, nv_ = int(np.ceil((hi[other] - lo[other]) / BC)), int(np.ceil(top / BC))
            im, seen = ortho(sel[facing], P[facing, other], P[facing, 1], lo[other], 0, nu_, nv_, BC)
            side_default = np.median(rgb[sel[facing]], 0) if facing.sum() > 500 else body
            origin, u, nrm = np.zeros(3), np.zeros(3), np.zeros(3)
            origin[ax], origin[other] = (lo[ax] if sgn < 0 else hi[ax]), lo[other]
            u[other], nrm[ax] = hi[other] - lo[other], sgn
            add_quad(f"{nm.replace(' ', '_')}_{tag}", origin, u, [0, top, 0], nrm, fill(im, seen, soften=2, default=side_default), "body", nm)
        print(f"  solid body for {nm}: {hi[0] - lo[0]:.2f} x {hi[2] - lo[2]:.2f} m, top at {top:.2f} m")

    # ---- tables and desks: the scan only sees the top, so give them a slab and legs ----
    solids = []
    for k, nm in part_name.items():
        if seeds[k]["label"] not in ("desk", "table", "dining table"):
            continue
        sel = np.where((t_part == k) & (t_n[:, 1] > 0.8))[0]
        if len(sel) < 20000:
            continue
        hh = np.histogram(pos[sel, 1], np.arange(0.3, 1.3, 0.02))
        top = float(hh[1][np.argmax(hh[0])] + 0.01)
        slab = sel[np.abs(pos[sel, 1] - top) < 0.04]
        lo, hi = np.percentile(pos[slab], 1, 0), np.percentile(pos[slab], 99, 0)
        col = [int(v) for v in np.median(rgb[slab], 0)]
        dark = [int(v * 0.55) for v in col]
        nu_, nv_ = int(np.ceil((hi[0] - lo[0]) / BC)), int(np.ceil((hi[2] - lo[2]) / BC))
        im, seen = ortho(slab, pos[slab, 0], pos[slab, 2], lo[0], lo[2], nu_, nv_, BC)
        add_quad(f"{nm.replace(' ', '_')}_top", [lo[0], top - 0.012, lo[2]], [hi[0] - lo[0], 0, 0], [0, 0, hi[2] - lo[2]], [0, 1, 0],
                 fill(im, seen, soften=3, default=col), "body", nm)
        solids.append({"host": nm, "lo": [float(lo[0]), top - 0.045, float(lo[2])], "hi": [float(hi[0]), top - 0.013, float(hi[2])], "rgb": col})
        for sx in (lo[0] + 0.04, hi[0] - 0.09):
            for sz in (lo[2] + 0.04, hi[2] - 0.09):
                solids.append({"host": nm, "lo": [float(sx), 0.0, float(sz)], "hi": [float(sx) + 0.05, top - 0.045, float(sz) + 0.05], "rgb": dark})
        print(f"  slab and legs for {nm}: {hi[0] - lo[0]:.2f} x {hi[2] - lo[2]:.2f} m, top at {top:.2f} m")

    # ---- measurements ----
    L, W = x1 - x0, z1 - z0
    perim = 2 * (L + W)
    json.dump({"frame_world_to_room": frame.tolist(), "rect": {"x0": x0, "x1": x1, "z0": z0, "z1": z1}, "ceiling_m": round(ceil_h, 2),
               "parts": parts, "models": models, "quads": quads, "solids": solids, "planes": planes, "wall_ref_lightness": round(ref_l, 1), "wall_rgb": tone_rgb,
               "measure": {"length_m": round(max(L, W), 2), "width_m": round(min(L, W), 2), "floor_m2": round(L * W, 1),
                           "perimeter_m": round(perim, 2), "wall_m2": round(perim * ceil_h, 1),
                           "wall_seen_m2": round(float(fa[wall].sum()), 1), "volume_m3": round(L * W * ceil_h, 1)}},
              open(os.path.join(out, "demo.json"), "w"), indent=1)
    print(f"wrote {out}: room.glb ({len(kept):,} triangles, {len(part_name)} movable pieces, {len(models)} models, {len(quads)} filled surfaces)")
