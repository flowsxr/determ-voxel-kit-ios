#!/usr/bin/env python3
"""Assemble a clean 3D room: flat floor and walls, plus a 3D model of each object at its measured place.

    .venv/bin/python tools/build_scene.py [recordings/rec_XXXX]

Needs <recording>/recon/room.glb (reconstruct.py + texture_mesh.py), <recording>/objects/ (find_objects.py) and
the generated models in <recording>/objects/models/ (<id>.glb textured, or <id>_shape.glb). Each model is
turned, scaled and moved until it best matches the depth points measured for that object, and that object
is cut out of the scanned surface. Objects without a model stay as scanned (and get an optional box).
Writes <recording>/scene/: scene.glb (walls, floor, models, boxes), room_cut.glb (the scan minus the
modelled objects), scene.json. View with: python3 tools/view_scene.py
"""
import argparse
import glob
import json
import os

import cv2
import numpy as np
import trimesh
from scipy.spatial import cKDTree

FLOOR_STANDING = {"bed", "office chair", "chair", "stool", "sofa", "desk", "table", "nightstand", "wardrobe", "cabinet",
                  "drawer unit", "bookshelf", "standing fan", "couch", "dining table"}


def yaw(theta):
    c, s = np.cos(theta), np.sin(theta)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def fit(model_pts, Q):
    """Best yaw / scale / position of a y-up model (points, centred on its box) against measured points Q.
    The model is sized to the measured extent, then slid until the measured points sit on its surface.
    Returns (score, theta, scale, translation)."""
    qlo, qhi = np.percentile(Q, 1, axis=0), np.percentile(Q, 99, axis=0)
    best = None
    for theta in np.radians(np.arange(0, 360, 10)):
        P0 = model_pts @ yaw(theta).T
        e = P0.max(0) - P0.min(0)
        base = float(np.median((qhi - qlo) / np.maximum(e, 1e-6)))
        for k in (0.8, 0.9, 1.0, 1.1, 1.25):
            s = base * k
            P = P0 * s
            t = (qlo + qhi) / 2 - (P.max(0) + P.min(0)) / 2
            for _ in range(12):
                d, j = cKDTree(P + t).query(Q)
                near = d < 0.25
                if near.sum() < 10:
                    break
                step = (Q[near] - (P + t)[j[near]]).mean(0)
                t += step
                if np.linalg.norm(step) < 0.002:
                    break
            d, _ = cKDTree(P + t).query(Q)
            # measured points should lie on the model, and the model should not stick far out of what was seen
            lo, hi = (P + t).min(0), (P + t).max(0)
            overhang = np.clip(qlo - lo, 0, None).sum() + np.clip(hi - qhi, 0, None).sum()
            score = float(np.minimum(d, 0.3).mean()) + 0.1 * float(overhang)
            if best is None or score < best[0]:
                best = (score, float(theta), float(s), t.copy())
    return best


def quad(corners, colour):
    m = trimesh.Trimesh(vertices=np.array(corners, float), faces=[[0, 1, 2], [0, 2, 3]], process=False)
    m.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
        baseColorFactor=colour, roughnessFactor=0.9, metallicFactor=0.0, doubleSided=False))
    return m


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec", nargs="?", help="recording folder (default: newest with objects/)")
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec = a.rec or max((os.path.dirname(os.path.dirname(f)) for f in glob.glob(os.path.join(here, "recordings", "rec_*", "objects", "objects.json"))),
                       key=os.path.getmtime, default=None)
    if not rec:
        raise SystemExit("no recording with objects/ found; run find_objects.py first")
    meta = json.load(open(os.path.join(rec, "objects", "objects.json")))
    room = json.load(open(os.path.join(rec, "recon", "room.json")))
    M = np.array(room["world_to_room"])                              # the frame texture_mesh.py chose: y up, floor at 0, walls square
    to_scene = lambda P: P @ M[:3, :3].T + M[:3, 3]
    scan = trimesh.load(os.path.join(rec, "recon", "room.glb"), force="mesh", process=False)
    S = np.asarray(scan.vertices)
    out = os.path.join(rec, "scene")
    os.makedirs(out, exist_ok=True)

    # ---- room shell: floor, and four walls around what the scan covered ----
    mid = S[(S[:, 1] > 0.3) & (S[:, 1] < 2.5)][:, [0, 2]]
    # Walls are where the points pile up along a line. First find the direction the walls run (the turn that
    # makes those pile-ups sharpest), then take the outermost strong pile-up on each side as the wall.
    def piles(t):
        e = np.arange(t.min() - 0.02, t.max() + 0.06, 0.04)
        return np.histogram(t, e)[0].astype(float), e
    best = None
    for deg in np.arange(0, 90, 1.0):
        c, s_ = np.cos(np.radians(deg)), np.sin(np.radians(deg))
        t = mid @ np.array([[c, s_], [-s_, c]]).T
        sharp = sum((piles(t[:, k])[0] ** 2).sum() for k in (0, 1))
        if best is None or sharp > best[0]:
            best = (sharp, deg)
    c, s_ = np.cos(np.radians(best[1])), np.sin(np.radians(best[1]))
    Rw = np.array([[c, s_], [-s_, c]])
    t = mid @ Rw.T
    lim = []
    for k in (0, 1):
        h, e = piles(t[:, k])
        strong = np.where(h > 0.2 * h.max())[0]
        lim.append((e[strong[0]] + 0.02, e[strong[-1]] + 0.02))
    (x0, x1), (z0, z1) = lim
    w, d = x1 - x0, z1 - z0
    g = 0.02                                                         # walls sit just behind the measured surface
    corners = (np.array([[x0 - g, z0 - g], [x1 + g, z0 - g], [x1 + g, z1 + g], [x0 - g, z1 + g]]) @ Rw).astype(np.float32)
    ceil = float(np.percentile(S[:, 1], 99.7))
    # paint the flat floor and walls in the colours the scan found there, so the filled-in parts blend with the scanned parts
    img = np.asarray(scan.visual.material.baseColorTexture.convert("RGB"))
    fuv = scan.visual.uv[scan.faces].mean(1)
    fcol = img[np.clip(((1 - fuv[:, 1]) * img.shape[0]).astype(int), 0, img.shape[0] - 1), np.clip((fuv[:, 0] * img.shape[1]).astype(int), 0, img.shape[1] - 1)]
    fn, fc = scan.face_normals, scan.triangles_center
    def tone(mask, default):
        if mask.sum() < 200:
            return default
        return list((np.median(fcol[mask], 0) / 255.0) ** 2.2) + [1.0]            # sRGB -> linear, as glTF expects
    floor_col = tone((fn[:, 1] > 0.9) & (fc[:, 1] < 0.15), [0.72, 0.66, 0.58, 1.0])
    wall_col = tone((np.abs(fn[:, 1]) < 0.2) & (fc[:, 1] > 1.6), [0.93, 0.92, 0.9, 1.0])
    scene = trimesh.Scene()
    centre = corners.mean(0)
    order = corners if np.cross(corners[1] - corners[0], corners[2] - corners[1]) < 0 else corners[::-1]
    scene.add_geometry(quad([[p[0], 0, p[1]] for p in order], floor_col), node_name="floor")
    for i in range(4):
        p, q = corners[i], corners[(i + 1) % 4]
        wall = [[p[0], 0, p[1]], [q[0], 0, q[1]], [q[0], ceil, q[1]], [p[0], ceil, p[1]]]
        n = np.cross(np.array(wall[1]) - wall[0], np.array(wall[2]) - wall[0])
        inward = np.array([centre[0] - p[0], 0, centre[1] - p[1]])
        if n @ inward < 0:                                           # walls are one-sided, facing in: you can look in from outside
            wall = wall[::-1]
        scene.add_geometry(quad(wall, wall_col), node_name=f"wall{i}")
    print(f"room shell {max(w, d):.2f} x {min(w, d):.2f} m, ceiling {ceil:.2f} m")

    # ---- objects ----
    placed, modelled = [], []
    for o in meta["objects"]:
        Q = to_scene(np.load(os.path.join(rec, "objects", "points", o["id"] + ".npy")).astype(np.float64))
        path = next((p for p in (os.path.join(rec, "objects", "models", o["id"] + e) for e in (".glb", "_shape.glb")) if os.path.exists(p)), None)
        qlo, qhi = np.percentile(Q, 1, axis=0), np.percentile(Q, 99, axis=0)
        if path is None:                                             # no model yet: a see-through box where it was measured
            if max(qhi - qlo) < 0.35:                                # small clutter: leave it out
                continue
            (bx, bz), (bw, bd), bang = cv2.minAreaRect(Q[:, [0, 2]].astype(np.float32))
            box = trimesh.creation.box(extents=[max(bw, 0.03), max(qhi[1] - qlo[1], 0.03), max(bd, 0.03)])
            Mb = np.eye(4)
            Mb[:3, :3] = yaw(-np.radians(bang))
            Mb[:3, 3] = [bx, (qlo[1] + qhi[1]) / 2, bz]
            box.apply_transform(Mb)
            box.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                baseColorFactor=[0.25, 0.45, 0.85, 0.28], alphaMode="BLEND", doubleSided=True))
            scene.add_geometry(box, node_name="box_" + o["id"])
            continue
        modelled.append(Q)
        mesh = trimesh.load(path, force="mesh")
        mesh.apply_translation(-(mesh.bounds[0] + mesh.bounds[1]) / 2)
        sample = np.asarray(mesh.sample(3000))
        on_floor = o["label"] in FLOOR_STANDING
        score, theta, s, t = fit(sample, Q)
        if score > 0.10:                                             # a model that does not match what was measured is worse than none
            print(f'{o["id"]:<20} model rejected: fit error {score * 100:.0f} cm')
            modelled.pop()
            continue
        Mo = np.eye(4)
        Mo[:3, :3] = yaw(theta) * s
        Mo[:3, 3] = t
        mesh.apply_transform(Mo)
        if not path.endswith(o["id"] + ".glb"):                      # untextured shape: plain grey
            mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                baseColorFactor=[0.62, 0.62, 0.65, 1.0], roughnessFactor=0.8, metallicFactor=0.0))
        scene.add_geometry(mesh, node_name=o["id"])
        size = mesh.bounds[1] - mesh.bounds[0]
        placed.append({"id": o["id"], "label": o["label"], "model": os.path.basename(path), "fit_error_m": round(score, 3),
                       "turn_deg": round(np.degrees(theta)), "scale": round(s, 3), "position": [round(float(c), 3) for c in t],
                       "size_m": [round(float(c), 2) for c in size], "stands_on_floor": on_floor})
        print(f'{o["id"]:<20} {"textured" if path.endswith(o["id"] + ".glb") else "shape   "} fit error {score * 100:.1f} cm, '
              f'size {size[0]:.2f} x {size[2]:.2f} x {size[1]:.2f} m')
    scene.export(os.path.join(out, "scene.glb"))
    # ---- the scanned surface, minus the objects that now have their own model and whatever lies outside the walls ----
    cen = scan.triangles_center
    inside = cen[:, [0, 2]] @ Rw.T
    keep = (inside[:, 0] > x0 - 0.15) & (inside[:, 0] < x1 + 0.15) & (inside[:, 1] > z0 - 0.15) & (inside[:, 1] < z1 + 0.15)
    if modelled:
        keep &= cKDTree(np.concatenate(modelled)).query(cen)[0] > 0.05
    scan.update_faces(keep)
    scan.remove_unreferenced_vertices()
    scan.export(os.path.join(out, "room_cut.glb"))
    print(f"scanned surface: kept {keep.sum():,} of {len(keep):,} triangles")
    json.dump({"room": {"length_m": round(float(max(w, d)), 2), "width_m": round(float(min(w, d)), 2), "ceiling_m": round(ceil, 2)},
               "placed": placed}, open(os.path.join(out, "scene.json"), "w"), indent=1)
    print(f"wrote {os.path.join(out, 'scene.glb')} with {len(placed)} models")
